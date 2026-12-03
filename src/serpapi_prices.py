"""SerpApi Home Depot searches with a strict free-plan budget and source provenance."""
import csv,json,hashlib,os,re,sqlite3
from datetime import datetime,timezone
from urllib.parse import urlencode,urlparse
from urllib.request import Request,urlopen
from urllib.error import HTTPError,URLError
import pennywatch as pw
SCHEMA="""CREATE TABLE IF NOT EXISTS serp_requests(id INTEGER PRIMARY KEY,month TEXT,run TEXT,store TEXT,engine TEXT,query TEXT,at TEXT,status TEXT,rows INTEGER DEFAULT 0,error TEXT);
CREATE TABLE IF NOT EXISTS serp_listings(store TEXT,internet_id TEXT,title TEXT,brand TEXT,price REAL,regular REAL,url TEXT,at TEXT,run TEXT,identity TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS serp_cursor(key TEXT PRIMARY KEY,pos INTEGER);
CREATE TABLE IF NOT EXISTS serp_status(key TEXT PRIMARY KEY,value TEXT);"""
TERMS=("Husky","Ryobi","Milwaukee","Hampton Bay","HDX","Everbilt","Commercial Electric","Glacier Bay","Home Decorators Collection","Defiant","Vigoro","lighting","storage","holiday")
CAP=230
def utc():return datetime.now(timezone.utc).isoformat()
def setup(cx):cx.executescript(SCHEMA)
def money(v):
 if isinstance(v,dict):v=v.get("value")
 try:
  if isinstance(v,str):v=v.replace("$","").replace(",","")
  out=float(v)
  return out if 0<=out<1000000 and out==out else None
 except (ValueError,TypeError):return None
def numeric(v):return str(v).strip() if re.fullmatch(r"\d{3,18}",str(v).strip()) else None
def store(v):
 s=str(v or "").strip().zfill(4)
 return s if s in pw.STORES else None
def request(url,params):
 req=Request(url+"?"+urlencode(params),headers={"Accept":"application/json","User-Agent":"PennyWatchNWLA-SerpApi/1.0"})
 try:
  with urlopen(req,timeout=30) as f:
   if f.status!=200:raise ValueError("Provider HTTP "+str(f.status))
   blob=f.read(4_000_001)
 except HTTPError as e:raise ValueError("Provider HTTP "+str(e.code)) from None
 except (URLError,TimeoutError):raise ValueError("Provider unreachable") from None
 if len(blob)>4_000_000:raise ValueError("Provider response too large")
 try:obj=json.loads(blob)
 except ValueError:raise ValueError("Provider invalid JSON") from None
 if not isinstance(obj,dict):raise ValueError("Provider returned invalid structure")
 return obj
def api(params,key):return request("https://serpapi.com/search.json",{**params,"api_key":key})
def account(key):return request("https://serpapi.com/account.json",{"api_key":key})
def check_account(raw):
 try:
  status=str(raw.get("account_status","Active")).lower()
  cost=float(raw.get("plan_monthly_price"))
  ceiling=int(raw["searches_per_month"])
  left=int(raw["plan_searches_left"])
 except (KeyError,TypeError,ValueError):raise ValueError("Unable to verify free account allowance")
 if status!="active" or cost!=0 or ceiling>250 or ceiling<1 or left<0:
  raise ValueError("Free SerpApi plan not verified; collection paused")
 return left
def context(payload,st,engine):
 if payload.get("error"):raise ValueError("Provider returned an error")
 if (payload.get("search_metadata") or {}).get("status")!="Success":raise ValueError("Search status not successful")
 params=payload.get("search_parameters") or {}
 if params.get("engine")!=engine or store(params.get("store_id"))!=st:
  raise ValueError("Response store/engine mismatch")
def cursor(cx,key,size,advance=1):
 row=cx.execute("SELECT pos FROM serp_cursor WHERE key=?",(key,)).fetchone()
 pos=(int(row[0]) if row else 0)%size
 cx.execute("INSERT OR REPLACE INTO serp_cursor VALUES(?,?)",(key,(pos+advance)%size))
 return pos
def url(pid,link):
 p=urlparse(str(link or ""))
 if p.scheme=="https" and p.hostname in ("www.homedepot.com","homedepot.com") and p.path.startswith("/p/"):return link
 return "https://www.homedepot.com/p/"+pid
def parse_listing(item,st,at):
 if not isinstance(item,dict):return None
 pid=numeric(item.get("product_id"));price=money(item.get("price"))
 if not pid or price is None:return None
 reg=money(item.get("price_was"))
 if reg is not None and reg<price:reg=None
 sku=numeric(item.get("store_sku_number"))
 brand=item.get("brand") or ""
 if isinstance(brand,dict):brand=brand.get("name") or ""
 return {"store":st,"internet_id":pid,"sku":sku,"title":str(item.get("title") or "")[:200],"brand":str(brand)[:80],"price":price,"regular":reg,"url":url(pid,item.get("link")),"at":at}
def save_listing(cx,item,run):
 vals=(item["store"],item["internet_id"],item["title"],item["brand"],item["price"],item["regular"],item["url"],item["at"],run)
 key=hashlib.sha256(repr(vals).encode()).hexdigest()
 return cx.execute("INSERT OR IGNORE INTO serp_listings VALUES(?,?,?,?,?,?,?,?,?,?)",(*vals,key)).rowcount
def reserve(cx,run,st,engine,q):
 month=utc()[:7]
 used=cx.execute("SELECT COUNT(*) FROM serp_requests WHERE month=?",(month,)).fetchone()[0]
 if used>=CAP:raise ValueError("Penny Watch SerpApi free budget reached")
 cx.execute("INSERT INTO serp_requests(month,run,store,engine,query,at,status) VALUES(?,?,?,?,?,?,'attempted')",(month,run,st,engine,q,utc()))
 id=cx.execute("SELECT last_insert_rowid()").fetchone()[0];cx.commit()
 return id
def finish(cx,id,status,rows=0,error=""):
 cx.execute("UPDATE serp_requests SET status=?,rows=?,error=? WHERE id=?",(status,rows,error[:130],id));cx.commit()
def candidate(cx):
 try:rows=cx.execute("SELECT sku,state_counts FROM free_community_leads WHERE active=1 ORDER BY reported_at DESC LIMIT 350").fetchall()
 except sqlite3.Error:return None
 eligible=[]
 for r in rows:
  try:s=json.loads(r["state_counts"] or "{}")
  except ValueError:s={}
  if numeric(r["sku"]) and any(int(s.get(x) or 0)>0 for x in ("LA","TX","AR","MS")):eligible.append(r["sku"])
 return eligible[cursor(cx,"sku",len(eligible))] if eligible else None
def run(cx,runid,api_key=None,fetch=None,account_fetch=None):
 setup(cx)
 key=api_key if api_key is not None else os.environ.get("SERPAPI_API_KEY","")
 if not key:
  cx.execute("INSERT OR REPLACE INTO serp_status VALUES('state','not_configured')");cx.commit()
  return {"status":"not_configured","listings":0,"sku_prices":0,"stores":{}}
 fetch=fetch or api;account_fetch=account_fetch or account
 try:left=check_account(account_fetch(key))
 except ValueError as e:
  cx.execute("INSERT OR REPLACE INTO serp_status VALUES('state','account_unavailable')");cx.commit()
  return {"status":"account_unavailable","message":str(e),"listings":0,"sku_prices":0,"stores":{}}
 except Exception:
  return {"status":"account_unavailable","message":"Unable to verify account quota","listings":0,"sku_prices":0,"stores":{}}
 start=cursor(cx,"terms",len(TERMS),3)
 statuses={};listings=0;prices=0;error=False
 for i,st in enumerate(pw.STORES):
  term=TERMS[(start+i)%len(TERMS)]
  if left<=10:statuses[st]={"status":"quota_reserved"};continue
  try:id=reserve(cx,runid,st,"home_depot",term)
  except ValueError:statuses[st]={"status":"budget_exhausted"};continue
  left-=1
  try:
   response=fetch({"engine":"home_depot","country":"us","q":term,"store_id":str(int(st)),"ps":"24"},key)
   context(response,st,"home_depot")
   items=response.get("products")
   if not isinstance(items,list):raise ValueError("Missing products list")
   at=utc();count=0;skcount=0
   for item in items[:24]:
    p=parse_listing(item,st,at)
    if not p:continue
    count+=save_listing(cx,p,runid)
    if p["sku"]:
     data={"store_id":st,"sku":p["sku"],"product_id":p["internet_id"],"name":p["title"],"brand":p["brand"],"price":p["price"],"regular_price":p["regular"],"source_url":p["url"],"observed_at":at,"source":"SerpApi Home Depot Search API","price_type":"online"}
     skcount+=pw.price(cx,data,runid)[2]
   finish(cx,id,"ok",count)
   statuses[st]={"status":"ok_partial_scope","listings":count,"sku_prices":skcount};listings+=count;prices+=skcount
  except Exception as e:
   msg=str(e) if isinstance(e,ValueError) else "Provider error"
   finish(cx,id,"error",0,msg)
   statuses[st]={"status":"error","reason":msg[:100]};error=True
   if "HTTP 401" in msg or "HTTP 403" in msg or "HTTP 429" in msg:break
 if (runid.endswith("-0500") or os.getenv("SERPAPI_PRODUCT_ON_MANUAL")=="1") and not error and left>10:
  sku=candidate(cx)
  if sku:
   st=pw.STORES[cursor(cx,"detailstore",len(pw.STORES))]
   try:id=reserve(cx,runid,st,"home_depot_product",sku)
   except ValueError:id=None
   if id:
    left-=1
    try:
     response=fetch({"engine":"home_depot_product","country":"us","store_id":str(int(st)),"store_sku":sku},key)
     context(response,st,"home_depot_product")
     item=response.get("product_results") or {}
     actual=numeric(item.get("store_sku_number"));pid=numeric(item.get("product_id"))
     value=money(item.get("price"))
     if actual!=sku or not pid or value is None:raise ValueError("SKU/product/price verification failed")
     data={"store_id":st,"sku":sku,"product_id":pid,"name":str(item.get("title") or ""), "brand":str(item.get("brand") or ""),"price":value,"regular_price":money(item.get("price_was")),"observed_at":utc(),"source":"SerpApi Home Depot Product API","source_url":url(pid,item.get("link")),"price_type":"online"}
     saved=pw.price(cx,data,runid)[2];prices+=saved;finish(cx,id,"ok",saved)
     statuses.setdefault(st,{})["detail"]="ok"
    except Exception as e:
     msg=str(e) if isinstance(e,ValueError) else "Provider product error"
     finish(cx,id,"error",0,msg);statuses.setdefault(st,{})["detail"]="error";error=True
 state="partial" if error else "ok_partial_scope" if listings or prices else "no_prices"
 cx.execute("INSERT OR REPLACE INTO serp_status VALUES('state',?)",(state,))
 cx.execute("INSERT OR REPLACE INTO serp_status VALUES('checked_at',?)",(utc(),));cx.commit()
 return {"status":state,"listings":listings,"sku_prices":prices,"stores":statuses,"remaining_estimate":left,"budget_cap":CAP}
def dashboard(cx,payload):
 setup(cx)
 items=[dict(r) for r in cx.execute("SELECT * FROM serp_listings ORDER BY at DESC LIMIT 800")]
 for x in items:
  reg=x.get("regular")
  x["drop_pct"]=round((reg-x["price"])*100/reg,1) if reg and reg>=x["price"] else None
 payload["serpapi_discovery"]=items
 payload["serpapi_status"]={r["key"]:r["value"] for r in cx.execute("SELECT * FROM serp_status")}
 payload["serpapi_status"]["month_used"]=cx.execute("SELECT COUNT(*) FROM serp_requests WHERE month=?",(utc()[:7],)).fetchone()[0]
 payload["serpapi_status"]["monthly_cap"]=CAP
 payload["serpapi_requests"]=[dict(r) for r in cx.execute("SELECT month,run,store,engine,query,at,status,rows,error FROM serp_requests ORDER BY id DESC LIMIT 60")]
 target=pw.DOCS/"data"/"serpapi-discovery.csv";target.parent.mkdir(parents=True,exist_ok=True)
 with target.open("w",newline="",encoding="utf-8") as f:
  w=csv.writer(f);w.writerow(["store","internet_id","title","brand","price","regular_price","markdown_pct","observed_at","url"])
  for x in items:w.writerow([x["store"],x["internet_id"],x["title"],x["brand"],x["price"],x["regular"],x["drop_pct"],x["at"],x["url"]])
 return payload

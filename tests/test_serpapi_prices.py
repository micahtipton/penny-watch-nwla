import json,os,sqlite3,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
import pennywatch as pw
import serpapi_prices as sp
class SerpApiTests(unittest.TestCase):
 def db(self):
  c=sqlite3.connect(":memory:");c.row_factory=sqlite3.Row
  c.executescript(pw.SCHEMA);sp.setup(c);return c
 def account(self,k):
  return {"account_status":"Active","plan_name":"Free","plan_monthly_price":0,"searches_per_month":250,"plan_searches_left":250}
 def result(self,param,key):
  st=param["store_id"];engine=param["engine"]
  if engine=="home_depot":
   return {"search_metadata":{"status":"Success"},
    "search_parameters":{"engine":engine,"store_id":st},
    "products":[{"product_id":"304163165","title":"Fixture sample "+st,
                 "price":15.85,"store_sku_number":"1002991354",
                 "link":"https://www.homedepot.com/p/example/304163165"}]}
  return {"search_metadata":{"status":"Success"},
   "search_parameters":{"engine":engine,"store_id":st},
   "product_results":{"product_id":"304163165","title":"Fixture product",
     "price":15.85,"store_sku_number":param["store_sku"],
     "link":"https://www.homedepot.com/p/example/304163165"}}
 def test_no_key_skips_everything(self):
  c=self.db()
  with patch.dict(os.environ,{"SERPAPI_API_KEY":""}):
   r=sp.run(c,"test-no-key")
  self.assertEqual(r["status"],"not_configured")
  self.assertEqual(c.execute("SELECT COUNT(*) FROM serp_requests").fetchone()[0],0)
 def test_three_store_search_and_persisted_budget(self):
  c=self.db()
  r=sp.run(c,"test-1300",api_key="fixture",fetch=self.result,account_fetch=self.account)
  self.assertEqual(r["listings"],3)
  self.assertEqual(r["sku_prices"],3)
  self.assertEqual({x for x in r["stores"]},set(pw.STORES))
  self.assertEqual(c.execute("SELECT COUNT(*) FROM serp_requests").fetchone()[0],3)
  self.assertEqual(c.execute("SELECT COUNT(*) FROM observations").fetchone()[0],3)
  self.assertEqual(c.execute("SELECT COUNT(*) FROM serp_listings").fetchone()[0],3)
  for record in c.execute("SELECT * FROM observations"):
   self.assertEqual(record["sku"],"1002991354")
   self.assertEqual(record["price_type"],"online")
 def test_no_false_sku_when_internet_only(self):
  r=sp.parse_listing({"product_id":"304163165","title":"Fixture","price":13.4},"0364",sp.utc())
  self.assertIsNone(r["sku"])
 def test_provider_store_mismatch_rejected(self):
  c=self.db()
  def wrong(p,key):
   response=self.result(p,key)
   response["search_parameters"]["store_id"]="9999"
   return response
  r=sp.run(c,"test-1300",api_key="fixture",fetch=wrong,account_fetch=self.account)
  self.assertEqual(r["listings"],0)
  self.assertEqual(r["sku_prices"],0)
  self.assertEqual(len(r["stores"]),3)
  self.assertTrue(all(v["status"]=="error" for v in r["stores"].values()))
 def test_paid_plan_fails_closed(self):
  c=self.db()
  def paid(k):return {"account_status":"Active","plan_monthly_price":25,"searches_per_month":1000,"plan_searches_left":1000}
  r=sp.run(c,"test-1300",api_key="fixture",fetch=self.result,account_fetch=paid)
  self.assertEqual(r["status"],"account_unavailable")
  self.assertEqual(c.execute("SELECT COUNT(*) FROM serp_requests").fetchone()[0],0)
 def test_hard_cap_prevents_requests(self):
  c=self.db();month=sp.utc()[:7]
  c.executemany("INSERT INTO serp_requests(month,run,store,engine,query,at,status) VALUES(?,?,?,?,?,?,?)",
   [(month,"prior","0364","home_depot","x",sp.utc(),"attempted")]*sp.CAP)
  r=sp.run(c,"test-1300",api_key="fixture",fetch=self.result,account_fetch=self.account)
  self.assertEqual(r["listings"],0)
  self.assertEqual(c.execute("SELECT COUNT(*) FROM serp_requests").fetchone()[0],sp.CAP)
 def test_product_detail_must_match_exact_sku(self):
  c=self.db()
  import free_sources
  free_sources.ensure(c)
  c.execute("""INSERT INTO free_community_leads(source,sku,name,reported_at,state_counts,source_url)
   VALUES('Fixture','1002991354','Example','2026-11-01T10:00:00+00:00','{"LA":1}','https://www.pennyrecon.com/item/1002991354/')""")
  def wrong_sku(p,k):
   r=self.result(p,k)
   if p["engine"]=="home_depot_product":
    r["product_results"]["store_sku_number"]="1009999999"
   return r
  with patch.dict(os.environ,{"SERPAPI_PRODUCT_ON_MANUAL":"1"}):
   r=sp.run(c,"test-manual",api_key="fixture",fetch=wrong_sku,account_fetch=self.account)
  self.assertEqual(r["sku_prices"],3)
  self.assertEqual(c.execute("SELECT COUNT(*) FROM serp_requests").fetchone()[0],4)
  self.assertEqual(c.execute("SELECT COUNT(*) FROM serp_requests WHERE status='error'").fetchone()[0],1)
 def test_dashboard_discovery_separate_from_real_sku(self):
  c=self.db()
  with tempfile.TemporaryDirectory() as d:
   with patch.object(pw,"DOCS",Path(d)):
    sp.run(c,"test-1300",api_key="fixture",fetch=self.result,account_fetch=self.account)
    payload={};sp.dashboard(c,payload)
    self.assertEqual(len(payload["serpapi_discovery"]),3)
    self.assertTrue((Path(d)/"data/serpapi-discovery.csv").exists())
if __name__=="__main__":unittest.main()

import os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SHOPIFY_STORE", "x.myshopify.com")
import retire


def fake_gql(scopes, active, archived, redirects, calls):
    def gql(q, v=None):
        if "currentAppInstallation" in q:
            return {"currentAppInstallation": {"accessScopes": [{"handle": s} for s in scopes]}}
        if "urlRedirects(" in q:
            return {"urlRedirects": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [{"path": p} for p in redirects]}}
        if "products(" in q:
            nodes = archived if "status:archived" in v["q"] and "-status" not in v["q"] else active
            return {"products": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}
        calls.append(("productUpdate" if "productUpdate" in q else "urlRedirectCreate", v))
        if "productUpdate" in q: return {"productUpdate": {"userErrors": []}}
        return {"urlRedirectCreate": {"userErrors": []}}
    return gql


def p(h, vendor="BC Racing"):
    return {"id": f"gid://shopify/Product/{h}", "handle": h, "vendor": vendor, "productType": ""}


class Retire(unittest.TestCase):
    def run_main(self, scopes, active, archived, redirects, dry=False, cap=500):
        calls = []
        with mock.patch.object(retire, "gql", fake_gql(scopes, active, archived, redirects, calls)), \
             mock.patch.object(retire, "DRY_RUN", dry), mock.patch.object(retire, "BACKFILL_MAX", cap):
            with self.assertRaises(SystemExit) as e:
                retire.main()
        return e.exception.code, calls

    def test_without_redirect_scope_nothing_is_archived_and_step_fails(self):
        code, calls = self.run_main(["write_products"], [p("a")], [], [])
        self.assertEqual(code, 1); self.assertEqual(calls, [])

    def test_archives_and_redirects_with_scope(self):
        code, calls = self.run_main(["write_online_store_navigation"], [p("a")], [], [])
        self.assertEqual(code, 0)
        self.assertEqual([c[0] for c in calls], ["productUpdate", "urlRedirectCreate"])

    def test_backfills_only_archived_without_redirect_up_to_cap(self):
        archived = [p("old1"), p("old2"), p("old3"), p("done")]
        code, calls = self.run_main(["write_online_store_navigation"], [], archived, ["/products/done"], cap=2)
        self.assertEqual(code, 0)
        made = [c[1]["r"]["path"] for c in calls if c[0] == "urlRedirectCreate"]
        self.assertEqual(made, ["/products/old1", "/products/old2"])
        self.assertTrue(all(c[1]["r"]["target"] == "/collections/suspension" for c in calls))

    def test_dry_run_changes_nothing(self):
        code, calls = self.run_main(["write_online_store_navigation"], [p("a")], [p("b")], [], dry=True)
        self.assertEqual(code, 0); self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()

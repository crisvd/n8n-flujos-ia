"""Static checks on the exported n8n workflows: no Docker, no network.

They encode the review a careful colleague would do by hand before importing a flow into production.
"""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_workflows  # noqa: E402

FILES = sorted((ROOT / "workflows").glob("*.json"))
LOADED = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in FILES}
WEBHOOK_FLOWS = {n: w for n, w in LOADED.items() if any(x["type"].endswith(".webhook") for x in w["nodes"])}


def targets(w, src):
    return [c["node"] for slot in w["connections"].get(src, {}).get("main", []) for c in slot]


def by_type(w, suffix):
    return [n for n in w["nodes"] if n["type"].endswith(suffix)]


class TestStructure(unittest.TestCase):
    def test_files_exist_and_match_the_generator(self):
        self.assertEqual(len(FILES), 5)
        self.assertEqual(build_workflows.main(["--check"]), 0, "run: python tools/build_workflows.py")

    def test_connections_point_to_existing_nodes(self):
        for name, w in LOADED.items():
            names = {n["name"] for n in w["nodes"]}
            self.assertEqual(len(names), len(w["nodes"]), f"{name}: duplicate node names")
            for src, outs in w["connections"].items():
                self.assertIn(src, names, name)
                for slot in outs["main"]:
                    for c in slot:
                        self.assertIn(c["node"], names, f"{name}: {src} -> {c['node']}")

    def test_ids_are_unique_and_stable(self):
        ids = [w["id"] for w in LOADED.values()]
        self.assertEqual(len(set(ids)), len(ids))
        node_ids = [n["id"] for w in LOADED.values() for n in w["nodes"]]
        self.assertEqual(len(set(node_ids)), len(node_ids))

    def test_every_node_is_reachable_from_a_trigger(self):
        triggers = ("webhook", "errorTrigger", "scheduleTrigger", "manualTrigger")
        for name, w in LOADED.items():
            seen = {n["name"] for n in w["nodes"] if n["type"].split(".")[-1] in triggers}
            frontier = list(seen)
            while frontier:
                for t in targets(w, frontier.pop()):
                    if t not in seen:
                        seen.add(t)
                        frontier.append(t)
            self.assertEqual({n["name"] for n in w["nodes"]} - seen, set(), f"{name}: unreachable nodes")


class TestGovernance(unittest.TestCase):
    def test_every_flow_except_the_handler_reports_errors_to_the_handler(self):
        handler_id = LOADED["00-error-handler.json"]["id"]
        for name, w in LOADED.items():
            if name.startswith("00-"):
                self.assertNotIn("errorWorkflow", w["settings"], "the handler must not point at itself")
            else:
                self.assertEqual(w["settings"].get("errorWorkflow"), handler_id, name)

    def test_executions_have_a_timeout(self):
        for name, w in LOADED.items():
            self.assertGreater(w["settings"].get("executionTimeout", 0), 0, name)

    def test_webhooks_authenticate_before_doing_anything(self):
        self.assertEqual(len(WEBHOOK_FLOWS), 3)
        for name, w in WEBHOOK_FLOWS.items():
            hook = by_type(w, ".webhook")[0]
            self.assertEqual(hook["parameters"]["httpMethod"], "POST", name)
            self.assertEqual(hook["parameters"]["responseMode"], "responseNode", name)
            first = targets(w, hook["name"])
            self.assertEqual(len(first), 1, name)
            guard = next(n for n in w["nodes"] if n["name"] == first[0])
            self.assertIn("INTAKE_API_KEY", guard["parameters"]["jsCode"], f"{name}: the first step must be the key check")
            self.assertIn("x-api-key", guard["parameters"]["jsCode"])
            self.assertIn("diff |=", guard["parameters"]["jsCode"], f"{name}: constant-time comparison")
            self.assertIn("expected.length >= 16", guard["parameters"]["jsCode"], f"{name}: refuse weak/missing keys")

    def test_nothing_reaches_the_bridge_without_passing_the_guard(self):
        for name, w in WEBHOOK_FLOWS.items():
            guard = targets(w, by_type(w, ".webhook")[0]["name"])[0]
            gate = targets(w, guard)[0]
            self.assertTrue(next(n for n in w["nodes"] if n["name"] == gate)["type"].endswith(".if"), name)
            true_branch = w["connections"][gate]["main"][0]
            self.assertTrue(all(c["node"].startswith("Bridge") for c in true_branch), name)
            false_branch = w["connections"][gate]["main"][1]
            self.assertEqual([c["node"] for c in false_branch], ["Respond"], name)

    def test_every_branch_ends_in_a_response(self):
        for name, w in WEBHOOK_FLOWS.items():
            responders = {n["name"] for n in by_type(w, ".respondToWebhook")}
            sinks = [n["name"] for n in w["nodes"] if not targets(w, n["name"]) and not n["type"].endswith(".stopAndError")]
            self.assertTrue(set(sinks) <= responders, f"{name}: a branch ends without answering the caller: {sinks}")

    def test_no_secrets_or_hardcoded_hosts_in_the_files(self):
        pattern = re.compile(r"(?i)(bearer\s+[a-z0-9._-]{8,}|api[_-]?key[\"']?\s*[:=]\s*[\"'][a-z0-9]{12,}|https?://(?!\{\{))")
        for p in FILES:
            text = p.read_text(encoding="utf-8")
            self.assertIsNone(pattern.search(text), f"{p.name}: looks like a secret or a hardcoded URL")
            self.assertNotIn("credentials", LOADED[p.name]["nodes"][0])

    def test_outbound_calls_use_environment_variables_and_have_limits(self):
        for name, w in LOADED.items():
            for n in by_type(w, ".httpRequest"):
                self.assertTrue(n["parameters"]["url"].startswith("={{ $env."), f"{name}/{n['name']}: URL must come from $env")
                self.assertIn("timeout", n["parameters"]["options"], f"{name}/{n['name']}: needs a timeout")
                self.assertTrue(n.get("retryOnFail") or n["parameters"]["method"] == "POST" and "decision" in n["parameters"]["url"],
                                f"{name}/{n['name']}: needs retries (the decision call is the documented exception)")

    def test_writes_are_idempotent_and_the_report_is_read_only(self):
        for name in ("01-invoice-intake.json", "02-support-intake.json", "03-ticket-decision.json"):
            for n in by_type(LOADED[name], ".httpRequest"):
                hdrs = {p["name"] for p in n["parameters"]["headerParameters"]["parameters"]}
                self.assertIn("Idempotency-Key", hdrs, f"{name}: a retried write must not be applied twice")
        for n in by_type(LOADED["04-daily-report.json"], ".httpRequest"):
            if "BRIDGE_URL" in n["parameters"]["url"]:
                self.assertEqual(n["parameters"]["method"], "GET", "the report must never change anything")

    def test_alert_text_never_forwards_the_payload(self):
        js = next(n for n in LOADED["00-error-handler.json"]["nodes"] if n["type"].endswith(".code"))["parameters"]["jsCode"]
        for forbidden in ("$json.body", "inputData", "JSON.stringify(e)", "$input"):
            self.assertNotIn(forbidden, js)

    def test_retried_failures_still_alert_a_person(self):
        for name in ("01-invoice-intake.json", "02-support-intake.json"):
            w = LOADED[name]
            self.assertEqual(len(by_type(w, ".stopAndError")), 1, name)
            for n in by_type(w, ".httpRequest"):
                self.assertEqual(n.get("onError"), "continueErrorOutput", name)
                self.assertEqual(n.get("maxTries"), 3, name)

    def test_docs_mention_every_workflow_and_variable(self):
        cfg = (ROOT / "docs" / "CONFIGURATION.md").read_text(encoding="utf-8")
        used = set(re.findall(r"\$env\.([A-Z_]+)", "".join(p.read_text(encoding="utf-8") for p in FILES)))
        self.assertTrue(used)
        for var in used:
            self.assertIn(var, cfg, f"{var} is used by a workflow but not documented")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for p in FILES:
            self.assertIn(p.name, readme, f"{p.name} not listed in the README")


if __name__ == "__main__":
    unittest.main()

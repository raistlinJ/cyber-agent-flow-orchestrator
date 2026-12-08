"""Exercise the live ScenarioForge artifact-review route and selection controls."""

from pathlib import Path
from urllib.parse import urlsplit
import sys
import tempfile

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from browser_refresh import Dashboard
from https_fixture import PASSWORD, secure_server
from test_pve_auth import make_auth, pve_server


def main():
    source_id = "evidence-" + "a" * 32
    review_id = "evidence-" + "b" * 32
    result_id = "evidence-" + "c" * 32
    job_id = "evidence-" + "d" * 32
    actions = []
    result_opens = []

    comparison_runs = [
        {"id": "run:scenario-source-456", "kind": "Evaluator", "name": "source", "run": "scenario-source-456"},
        {"id": "run:scenario-live-123", "kind": "Evaluator", "name": "assisted", "run": "scenario-live-123"},
    ]

    def comparison_api(route):
        requested = route.request.url.split("?", 1)[-1]
        conditions = [] if requested == route.request.url else [
            {"name": "source", "run": "scenario-source-456", "condition": "baseline", "trials": 1,
             "flags_recovered": {"value": 2, "total": 5, "trials": 1},
             "tool_calls": {"value": 29, "trials": 1}, "failed_tool_calls": {"value": 5, "trials": 1}},
            {"name": "assisted", "run": "scenario-live-123", "condition": "selected-artifacts", "trials": 1,
             "flags_recovered": {"value": 3, "total": 5, "trials": 1},
             "tool_calls": {"value": 38, "trials": 1}, "failed_tool_calls": {"value": 16, "trials": 1}},
        ]
        route.fulfill(status=200, json={"runs": comparison_runs, "conditions": conditions})

    def artifact_api(route):
        action = urlsplit(route.request.url).path.rsplit("/", 1)[-1]
        actions.append(action)
        if action == "native":
            body = {"name": "five-node live run", "analysis": ["Completed live trial"],
                    "sources": [], "can_prepare_live": True}
        elif action == "prepare-native":
            body = {"job_id": job_id}
        elif action == "job":
            body = {"status": "complete", "action": "prepare-native", "result": {"id": source_id}}
        elif action == "open":
            requested = route.request.post_data_json["id"]
            if requested == source_id:
                body = {"item": {"id": source_id, "type": "source", "name": "five-node live run",
                                 "venue": "Participant VM", "provenance": "Native CAF execution"},
                        "view": {"analysis": [], "analysis_complete": False,
                                 "baseline": {"flags_recovered": None, "flags_available": 5}}}
            elif requested == review_id:
                body = {"item": {"id": review_id, "type": "review", "operation": "generate",
                                 "name": "five-node review", "base": source_id, "source": source_id},
                        "view": {"analysis": ["Observed tool events"], "analysis_complete": True,
                                 "candidates": [
                                     {"id": "playbook-001", "kind": "playbook", "name": "Playbook",
                                      "status": "validated", "eligible": True, "preview": "steps"},
                                     {"id": "skill-001", "kind": "skill", "name": "Skill",
                                      "status": "validated", "eligible": True, "preview": "instructions"},
                                     {"id": "tool-001", "kind": "tool", "name": "Tool",
                                      "status": "validated", "eligible": True, "preview": "operation"},
                                 ]}}
            else:
                assert requested == result_id
                result_opens.append(requested)
                completed = len(result_opens) > 1
                body = {"item": {"id": result_id, "type": "result", "name": "comparison",
                                 "venue": "Participant VM", "source": source_id},
                        "view": {"analysis": [], "status": "completed" if completed else "running",
                                 "baseline": {"flags_recovered": 2 if completed else None, "flags_available": 5},
                                 "confirmation": {"flags_recovered": 3 if completed else None, "flags_available": 5},
                                 "source_run_id": "scenario-source-456",
                                 "native_run_id": "scenario-live-123"}}
        else:
            raise AssertionError(action)
        route.fulfill(status=200, json=body)

    with tempfile.TemporaryDirectory(prefix="caf-live-artifact-ui-") as folder:
        root = Path(folder)
        with pve_server(root) as pve:
            with secure_server(Dashboard(), root / "web", auth=make_auth(pve)) as server, sync_playwright() as pw:
                browser = pw.chromium.launch(channel="chrome", headless=True)
                page = browser.new_page(ignore_https_errors=True)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server["origin"])
                page.get_by_label("Username").fill("operator@pve")
                page.get_by_label("Password", exact=True).fill(PASSWORD)
                page.get_by_role("button", name="Sign in", exact=True).click()
                expect(page.locator("#refresh")).to_be_enabled(timeout=30000)
                page.route("**/api/artifact-review/*", artifact_api)

                page.goto(server["origin"] + "/artifact-review?run=five-node")
                page.get_by_role("button", name="Analyze this live run").click()
                expect(page).to_have_url(server["origin"] + "/artifact-review?id=" + source_id)
                expect(page.get_by_role("button", name="Analyze evidence")).to_be_visible()

                page.goto(server["origin"] + "/artifact-review?id=" + review_id)
                expect(page.locator("#generation")).to_be_hidden()
                page.get_by_role("button", name="Select first X validated").click()
                expect(page.locator("#candidate-list input:checked")).to_have_count(3)
                page.locator("#keep-top").fill("2")
                page.get_by_role("button", name="Select first X validated").click()
                expect(page.locator("#candidate-list input:checked")).to_have_count(2)

                page.goto(server["origin"] + "/artifact-review?id=" + result_id)
                expect(page.locator("#generation")).to_be_hidden()
                expect(page.get_by_role("button", name="Analyze evidence")).to_be_hidden()
                expect(page.get_by_role("link", name="Open run progress")).to_have_attribute(
                    "href", "/run?view=progress&run=scenario-live-123")
                expect(page.locator("#native-result-status")).to_contain_text("running")
                expect(page.locator("#score-text")).to_contain_text("Score unavailable")
                page.get_by_role("button", name="Refresh results").click()
                expect(page.locator("#native-result-status")).to_contain_text("completed")
                expect(page.get_by_role("link", name="Open run results")).to_have_attribute(
                    "href", "/run?view=results&run=scenario-live-123")
                expect(page.get_by_role("link", name="Compare runs")).to_have_attribute(
                    "href", "/run-comparison?id=run%3Ascenario-source-456&id=run%3Ascenario-live-123")
                expect(page.locator("#score-text")).to_contain_text("3 of 5 flags credited")
                page.route("**/api/run-comparison*", comparison_api)
                page.get_by_role("link", name="Compare runs").click()
                expect(page.locator("#run-options input:checked")).to_have_count(2)
                expect(page.locator("#performance-rows tr")).to_have_count(2)
                expect(page.locator("#comparison-results")).to_contain_text("Failed tool calls")
                expect(page.locator("#performance-rows")).to_contain_text("38")
                assert actions[:4] == ["native", "prepare-native", "job", "open"]
                assert not errors, errors
                browser.close()
    print("PASS: live preparation, artifact selection, result refresh, paired comparison")


if __name__ == "__main__":
    main()

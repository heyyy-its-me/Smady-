import json
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_lead_ai_parse_does_not_assign_plausible_score_when_model_output_is_missing():
    workflow_path = REPO_ROOT / "n8n_workflows" / "Lead Management V2 with Google Maps (sanitized).json"
    workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
    node = next(node for node in workflow["nodes"] if node["name"] == "Parse AI Score")

    assert "AI scoring failed in batch processing" in node["parameters"]["jsCode"]
    assert "lead_score: 0, priority: 'Low', icp_tier: 'unknown'" in node["parameters"]["jsCode"]
    assert "lead_score: 40" not in node["parameters"]["jsCode"]


def test_lead_generation_ui_checks_terminal_callback_before_refreshing_results():
    context = (REPO_ROOT / "frontend" / "src" / "context" / "AppDataContext.tsx").read_text(encoding="utf-8")

    assert context.count("if (result.status !== \"completed\")") == 1
    assert "await refreshLeads();" in context


def test_reports_page_does_not_import_or_substitute_sample_report_metrics():
    reports = (REPO_ROOT / "frontend" / "src" / "pages" / "Reports.tsx").read_text(encoding="utf-8")

    assert "@/mock/reports" not in reports
    assert "Account analytics could not be loaded" in reports
    assert "?? []" in reports

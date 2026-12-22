"""Tests for validate_testplan() and the testplan JSON Schema."""
import pytest
from covsight.core.ncdb.testplan_yaml import validate_testplan


def _minimal_tp():
    return {"name": "tp1", "stage": "V1"}


def _minimal_plan(**extra):
    d = {"testpoints": [_minimal_tp()]}
    d.update(extra)
    return d


# ── happy-path tests ──────────────────────────────────────────────────────────

class TestValidateValid:
    def test_minimal_plan_is_valid(self):
        assert validate_testplan({}) == []

    def test_full_testpoint_fields(self):
        plan = _minimal_plan()
        plan["testpoints"] = [{
            "name": "tp", "stage": "V1",
            "desc": "A testpoint",
            "tests": ["test_a", "test_b"],
            "tags": ["smoke"],
            "na": False,
            "owner": "alice",
            "priority": "high",
            "weight": 3,
            "requirements": [
                {"system": "JIRA", "item_id": "REQ-1", "url": "http://x"}
            ],
            "coverage": [
                {"type": "covergroup", "path": "top.dut.cg*", "desc": "cg"}
            ],
            "custom": {"foo": "bar"},
        }]
        assert validate_testplan(plan) == []

    def test_goals_nested(self):
        plan = {
            "goals": [{
                "id": "g1", "title": "Goal 1",
                "goals": [{"id": "g1.1", "title": "Sub-goal"}],
                "testpoints": [{"name": "tp", "stage": "V1"}],
            }],
        }
        assert validate_testplan(plan) == []

    def test_all_priority_values(self):
        for prio in ("high", "medium", "low", ""):
            plan = {"testpoints": [{"name": "tp", "stage": "V1", "priority": prio}]}
            assert validate_testplan(plan) == [], f"priority={prio!r} should be valid"

    def test_all_coverage_types(self):
        types = [
            "covergroup", "coverpoint", "cross",
            "assertion", "expression", "toggle",
            "line", "branch", "functional",
        ]
        for ct in types:
            plan = {"testpoints": [{
                "name": "tp", "stage": "V1",
                "coverage": [{"type": ct, "path": "top.*"}],
            }]}
            assert validate_testplan(plan) == [], f"coverage type {ct!r} should be valid"

    def test_all_goal_status_values(self):
        for status in ("planned", "in_progress", "complete", "waived", ""):
            plan = {"goals": [{"id": "g1", "title": "T", "status": status}]}
            assert validate_testplan(plan) == [], f"status={status!r} should be valid"

    def test_imports_entry(self):
        plan = {"imports": [{"path": "other.yaml"},
                             {"path": "x.yaml", "substitutions": {"k": "v"}}]}
        assert validate_testplan(plan) == []

    def test_top_level_metadata(self):
        plan = {
            "format_version": 2,
            "name": "uart",
            "description": "UART testplan",
            "owner": "bob",
            "tags": ["module", "uart"],
            "substitutions": {"baud": "9600"},
            "custom": {"dept": "hw-verify"},
        }
        assert validate_testplan(plan) == []

    def test_covergroup_with_coverpoints(self):
        plan = {"covergroups": [{
            "name": "cg_baud",
            "desc": "Baud rate covergroup",
            "coverpoints": [
                {"name": "cp_baud", "desc": "Baud value", "path": "top.cg.cp_baud"},
            ],
            "custom": {"tool": "vcs"},
        }]}
        assert validate_testplan(plan) == []


# ── error-path tests ──────────────────────────────────────────────────────────

class TestValidateInvalid:
    def test_testpoint_missing_name(self):
        errors = validate_testplan({"testpoints": [{"stage": "V1"}]})
        assert errors, "expected error for missing 'name'"

    def test_testpoint_missing_stage(self):
        errors = validate_testplan({"testpoints": [{"name": "tp"}]})
        assert errors, "expected error for missing 'stage'"

    def test_goal_missing_id(self):
        errors = validate_testplan({"goals": [{"title": "G"}]})
        assert errors, "expected error for missing 'id'"

    def test_goal_missing_title(self):
        errors = validate_testplan({"goals": [{"id": "g1"}]})
        assert errors, "expected error for missing 'title'"

    def test_bad_priority_value(self):
        plan = {"testpoints": [{"name": "tp", "stage": "V1", "priority": "x" * 33}]}
        errors = validate_testplan(plan)
        assert errors, "expected error for a priority that is not a short label"

    def test_bad_coverage_type(self):
        plan = {"testpoints": [{
            "name": "tp", "stage": "V1",
            "coverage": [{"type": "fsm", "path": "top.*"}],
        }]}
        errors = validate_testplan(plan)
        assert errors, "expected error for invalid coverage type 'fsm'"

    def test_bad_goal_status(self):
        plan = {"goals": [{"id": "g1", "title": "T", "status": "blocked"}]}
        errors = validate_testplan(plan)
        assert errors, "expected error for invalid status 'blocked'"

    def test_coverage_binding_missing_path(self):
        plan = {"testpoints": [{
            "name": "tp", "stage": "V1",
            "coverage": [{"type": "covergroup"}],
        }]}
        errors = validate_testplan(plan)
        assert errors, "expected error for missing coverage 'path'"

    def test_import_entry_missing_path(self):
        errors = validate_testplan({"imports": [{"substitutions": {"k": "v"}}]})
        assert errors, "expected error for import entry missing 'path'"

    def test_unknown_top_level_property(self):
        errors = validate_testplan({"not_a_known_key": 42})
        assert errors, "expected error for unknown top-level property"

    def test_weight_must_be_integer(self):
        plan = {"testpoints": [{"name": "tp", "stage": "V1", "weight": "high"}]}
        errors = validate_testplan(plan)
        assert errors, "expected error for non-integer weight"

    def test_tags_must_be_array(self):
        plan = {"testpoints": [{"name": "tp", "stage": "V1", "tags": "smoke"}]}
        errors = validate_testplan(plan)
        assert errors, "expected error for non-array tags"


# ── plain install ─────────────────────────────────────────────────────────────

class TestPlainInstall:
    """The check runs without the ``validate`` extra, and never skips a rule."""

    def test_works_without_jsonschema(self, monkeypatch):
        import sys
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        assert validate_testplan({"testpoints": [{"name": "a", "stage": "V1"}]}) == []
        assert validate_testplan({"testpoints": [{"name": "a"}]}) == [
            "testpoints/0: 'stage' is a required property"]

    def test_unknown_keyword_is_refused(self):
        from covsight.core.schema.check import schema_errors
        with pytest.raises(NotImplementedError, match="pattern"):
            list(schema_errors("x", {"type": "string", "pattern": "y"}))

    @pytest.mark.parametrize("plan", [
        [],
        {"nope": 1},
        {"format_version": 0},
        {"format_version": True},
        {"format_version": 1.0},
        {"tags": "x"},
        {"tags": ["x", 1]},
        {"goals": [{"id": "g", "title": "t", "status": "odd",
                    "goals": [{"id": "h"}]}]},
        {"testpoints": [{"name": "a", "stage": "V1", "weight": 0, "na": 1,
                         "priority": "x" * 33, "deferred": "",
                         "coverage": [{"type": "bun", "path": 3}]}]},
    ])
    def test_agrees_with_jsonschema(self, plan):
        jsonschema = pytest.importorskip("jsonschema")
        import json
        from importlib.resources import files
        from covsight.core.schema.check import schema_errors
        schema = json.loads(files("covsight.core.schema")
                            .joinpath("testplan.schema.json").read_text())
        theirs = [(tuple(e.absolute_path), e.validator != "minLength" and e.message)
                  for e in jsonschema.Draft7Validator(schema).iter_errors(plan)]
        # jsonschema words an empty string differently from release to release
        ours = [(p, "too short" not in m and m) for p, m in schema_errors(plan, schema)]
        assert sorted(ours, key=str) == sorted(theirs, key=str)


# ── fields added in 0.3 ───────────────────────────────────────────────────────

_NEW = {
    "substitutions": {"seed": ["1", "2"]},
    "testpoints": [
        {"name": "STOP-2", "stage": "V1", "priority": "P1",
         "tests": ["stop_s1"], "must_fail_tests": ["live_stop_s{seed}"],
         "coverage": [
             {"type": "bin", "path": "cg_stop.target.other"},
             {"type": "covergroup", "path": "cg_later", "deferred": "next chip"}]},
        {"name": "CFG-1", "stage": "V2", "deferred": "configurations come later"},
    ],
}


class TestNewFields:
    def _check(self, plan):
        stop, cfg = plan.testpoints
        assert stop.priority == "P1"
        assert stop.must_fail_tests == ["live_stop_s1", "live_stop_s2"]
        assert [(b.type, b.deferred) for b in stop.coverage] == [
            ("bin", ""), ("covergroup", "next chip")]
        assert (stop.deferred, cfg.deferred) == ("", "configurations come later")

    def test_load_and_round_trip(self, tmp_path, recwarn):
        import json
        from covsight.core.ncdb.testplan import Testplan
        from covsight.core.ncdb.testplan_yaml import load_testplan
        path = tmp_path / "plan.json"
        path.write_text(json.dumps(_NEW))
        assert validate_testplan(_NEW) == []
        plan = load_testplan(str(path))
        assert not recwarn.list                 # "bin" is a known type
        self._check(plan)
        self._check(Testplan.from_bytes(plan.serialize()))
        assert validate_testplan(plan.to_dict()) == []

    def test_a_plan_without_them_is_written_as_before(self):
        from covsight.core.ncdb.testplan import CoverageBinding, Testplan, Testpoint
        plan = Testplan(testpoints=[Testpoint(
            "a", "V1", coverage=[CoverageBinding("cross", "cg.x")])])
        row = plan.to_dict()["testpoints"][0]
        assert not {"must_fail_tests", "deferred"} & row.keys()
        assert row["coverage"] == [{"type": "cross", "path": "cg.x", "desc": ""}]

    def test_a_deferral_needs_a_reason(self):
        from covsight.core.ncdb.testplan import Testplan
        raw = {"testpoints": [{"name": "a", "stage": "V1", "deferred": True}]}
        assert validate_testplan(raw)
        assert Testplan.from_dict(raw).testpoints[0].deferred == "no reason given"

    def test_na_is_read_from_a_file(self, tmp_path):
        from covsight.core.ncdb.testplan_yaml import load_testplan
        path = tmp_path / "plan.yaml"
        path.write_text("testpoints:\n- {name: a, stage: V1, na: true}\n"
                        "- {name: b, stage: V1, tests: [N/A]}\n"
                        "- {name: c, stage: V1}\n")
        assert [t.na for t in load_testplan(str(path)).testpoints] == [True, True, False]

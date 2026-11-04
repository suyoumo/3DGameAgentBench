import importlib.util
import json
import pathlib
import tempfile
import types
import unittest
from unittest.mock import patch

HERE = pathlib.Path(__file__).resolve().parent
module_spec = importlib.util.spec_from_file_location("functional_judge", HERE / "run.py")
runner = importlib.util.module_from_spec(module_spec)
module_spec.loader.exec_module(runner)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self.temp.name)
        self.source = self.base / "source"
        self.source.mkdir()
        (self.source / "index.html").write_text("<html>game</html>")
        manifest = {"index.html": runner.digest(self.source / "index.html")}
        spec = {"input": {"rubrics": [{"id": "P1", "text": "one", "weight": 1},
                                      {"id": "P2", "text": "two", "weight": 1}]},
                "detailed_rubrics": {"rubrics": [
                    {"criterion_id": "P1", "atoms": [], "unresolved": []},
                    {"criterion_id": "P2", "atoms": [], "unresolved": ["unspecified scope"]}]}}
        material = {"source_manifest": manifest, "spec": spec, "policy": {"mode": "state"},
                    "native_input": {"observations": []}}
        self.refs = {}
        for name, data in material.items():
            self.add_ref(name, data)
        review = {"source_identity": runner.stable_hash(manifest),
                  "spec_sha256": self.refs["spec"]["sha256"],
                  "policy_sha256": self.refs["policy"]["sha256"],
                  "parents": {"P1": {"status": "PASS", "reason": "actual check",
                                     "required_checks": {"native": "PASS"}},
                              "P2": {"status": "UNKNOWN", "reason": "undefined",
                                     "resolution_kind": "specification"}}}
        self.add_ref("review", review)
        self.config = self.base / "config.json"
        runner.write(self.config, {"schema": "functional-judge/v1",
                                   "adapter": "u008-opus-cp6", "source": str(self.source),
                                   "entry": "index.html", "work": str(self.base / "run"),
                                   "inputs": self.refs})
        self.response = types.SimpleNamespace(returncode=0, stderr="", stdout=json.dumps(
            {"checks": [{"name": "native", "status": "PASS"}]}))

    def tearDown(self):
        self.temp.cleanup()

    def add_ref(self, name, value):
        path = self.base / (name + ".json")
        runner.write(path, value)
        self.refs[name] = {"path": str(path), "sha256": runner.digest(path)}

    def test_repeat_is_cached_and_unknown_does_not_become_zero(self):
        with patch.object(runner.subprocess, "run", return_value=self.response) as local:
            first = runner.run(self.config, "run")
            second = runner.run(self.config, "run")
        self.assertEqual(local.call_count, 1)
        self.assertEqual(first["status"], "completed")
        self.assertEqual(second["status"], "cached")
        self.assertEqual(second["local_check_calls_this_run"], 0)
        self.assertIsNone(first["full_score_percent"])
        self.assertEqual(first["score_lower_percent"], 50)
        self.assertEqual(first["score_upper_percent"], 100)
        packets = runner.read(self.base / "run/review-packets.json")
        self.assertFalse(packets[0]["send_to_model"])
        self.assertEqual(first["model_tokens"], 0)
        document = runner.read(self.base / "run/results.json")
        self.assertEqual(document["protocol_version"], "functional-judge/v1")
        self.assertEqual(document["admission_status"], "diagnostic")
        for row in document["parents"]:
            contract = row["evidence_contract"]
            self.assertEqual(contract["evaluation_mode"], "code")
            self.assertEqual(contract["evidence_method"], "offline_codejudge")
            self.assertEqual(contract["admission_status"], "diagnostic")
            self.assertEqual(contract["execution_status"], "completed")
            self.assertEqual(contract["spec_sha256"], self.refs["spec"]["sha256"])
            self.assertTrue(contract["source_sha256"])
            self.assertTrue(contract["runtime_sha256"])
            self.assertTrue(contract["evaluator_code_sha256"])

    def test_component_test_method_is_explicit_but_still_diagnostic(self):
        review = runner.read(self.refs["review"]["path"])
        review["parents"]["P1"]["evidence_method"] = "component_test"
        review["parents"]["P1"]["evidence_protocol"] = "component-test/v1"
        self.add_ref("review", review)
        config = runner.read(self.config)
        config["inputs"] = self.refs
        runner.write(self.config, config)
        with patch.object(runner.subprocess, "run", return_value=self.response):
            runner.run(self.config, "run")
        document = runner.read(self.base / "run/results.json")
        contract = document["parents"][0]["evidence_contract"]
        self.assertEqual(contract["evidence_method"], "component_test")
        self.assertEqual(contract["evidence_protocol"], "component-test/v1")
        self.assertEqual(contract["admission_status"], "diagnostic")
        self.assertFalse(document["formal_ranking"])

    def test_source_change_rejected_before_any_execution(self):
        (self.source / "index.html").write_text("changed")
        with patch.object(runner.subprocess, "run") as local:
            with self.assertRaisesRegex(ValueError, "Original Source differs"):
                runner.run(self.config, "run")
        local.assert_not_called()

    def test_changed_input_cannot_reuse_a_completed_score(self):
        with patch.object(runner.subprocess, "run", return_value=self.response):
            runner.run(self.config, "run")
        self.add_ref("native_input", {"observations": ["different"]})
        config = runner.read(self.config)
        config["inputs"] = self.refs
        runner.write(self.config, config)
        with self.assertRaisesRegex(ValueError, "new work directory"):
            runner.run(self.config, "run")

    def test_corrupted_output_is_rejected(self):
        with patch.object(runner.subprocess, "run", return_value=self.response):
            runner.run(self.config, "run")
        (self.base / "run/report.html").write_text("corrupt")
        with self.assertRaisesRegex(ValueError, "Cached output corrupted"):
            runner.run(self.config, "run")

    def test_interrupted_report_reuses_completed_local_check(self):
        with patch.object(runner.subprocess, "run", return_value=self.response) as local:
            with patch.object(runner, "report", side_effect=RuntimeError("interrupted")):
                with self.assertRaises(RuntimeError):
                    runner.run(self.config, "run")
            result = runner.run(self.config, "run")
        self.assertEqual(local.call_count, 1)
        self.assertEqual(result["local_check_calls_this_run"], 0)

    def test_contradiction_does_not_copy_a_pass(self):
        response = types.SimpleNamespace(returncode=0, stderr="", stdout=json.dumps(
            {"checks": [{"name": "native", "status": "FAIL"}]}))
        with patch.object(runner.subprocess, "run", return_value=response):
            result = runner.run(self.config, "run")
        self.assertEqual(result["unknown"], 2)
        self.assertEqual(result["pass"], 0)

    def test_adapter_error_is_not_game_failure(self):
        response = types.SimpleNamespace(returncode=1, stderr="missing API", stdout="")
        with patch.object(runner.subprocess, "run", return_value=response):
            with self.assertRaisesRegex(ValueError, "not a game FAIL"):
                runner.run(self.config, "run")
        self.assertFalse((self.base / "run/results.json").exists())

    def test_review_for_other_source_rejected(self):
        value = runner.read(self.refs["review"]["path"])
        value["source_identity"] = "another"
        self.add_ref("review", value)
        config = runner.read(self.config)
        config["inputs"] = self.refs
        runner.write(self.config, config)
        with self.assertRaisesRegex(ValueError, "Review is for another"):
            runner.run(self.config, "preflight")

    def test_changed_nested_picture_rejected_even_if_review_json_is_unchanged(self):
        image = self.base / "picture.png"
        image.write_bytes(b"original image")
        review = runner.read(self.refs["review"]["path"])
        review["parents"]["P1"]["evidence_refs"] = [
            {"path": str(image), "sha256": runner.digest(image)}]
        self.add_ref("review", review)
        config = runner.read(self.config)
        config["inputs"] = self.refs
        runner.write(self.config, config)
        with patch.object(runner.subprocess, "run", return_value=self.response):
            runner.run(self.config, "run")
        image.write_bytes(b"modified image")
        with self.assertRaisesRegex(ValueError, "Nested evidence changed"):
            runner.run(self.config, "run")

    def custom_adapter(self):
        script = self.base/"checker.py"
        script.write_text("print('unused')")
        descriptor = self.base/"adapter.json"
        runner.write(descriptor, {"schema":"functional-judge-adapter/v1","id":"another-task",
                                 "checker":{"path":str(script),"sha256":runner.digest(script)}})
        config = runner.read(self.config)
        config["adapter"] = {"path":str(descriptor),"sha256":runner.digest(descriptor)}
        runner.write(self.config, config)
        return script

    def test_custom_python_adapter_uses_same_runner(self):
        script = self.custom_adapter()
        with patch.object(runner.subprocess,"run",return_value=self.response) as process:
            value=runner.run(self.config,"run")
        self.assertEqual(process.call_args.args[0][0],runner.sys.executable)
        self.assertEqual(process.call_args.args[0][1],str(script.resolve()))
        self.assertEqual(value["pass"],1)

    def test_modified_adapter_rejected_before_call(self):
        script=self.custom_adapter()
        script.write_text("changed")
        with patch.object(runner.subprocess,"run") as process:
            with self.assertRaisesRegex(ValueError,"Adapter script SHA"):
                runner.run(self.config,"run")
        process.assert_not_called()

    def test_local_check_rules_can_score_complete_parent(self):
        review=runner.read(self.refs["review"]["path"])
        review["parents"]["P1"].update(status="CHECKS",covered_atoms=[])
        self.add_ref("review",review)
        config=runner.read(self.config);config["inputs"]=self.refs;runner.write(self.config,config)
        with patch.object(runner.subprocess,"run",return_value=self.response):
            value=runner.run(self.config,"run")
        self.assertEqual(value["pass"],1)

    def test_auto_score_rejects_partial_parent_atom_coverage(self):
        spec=runner.read(self.refs["spec"]["path"])
        spec["detailed_rubrics"]["rubrics"][0]["atoms"]=[{"id":"A1"},{"id":"A2"}]
        self.add_ref("spec",spec)
        review=runner.read(self.refs["review"]["path"])
        review["spec_sha256"]=self.refs["spec"]["sha256"]
        review["parents"]["P1"].update(status="CHECKS",covered_atoms=["A1"])
        self.add_ref("review",review)
        config=runner.read(self.config);config["inputs"]=self.refs;runner.write(self.config,config)
        with patch.object(runner.subprocess,"run",return_value=self.response):
            with self.assertRaisesRegex(ValueError,"every published atom"):
                runner.run(self.config,"run")

    def test_invalid_weight_cannot_change_score_denominator(self):
        spec=runner.read(self.refs["spec"]["path"]);spec["input"]["rubrics"][0]["weight"]=float("nan")
        self.add_ref("spec",spec)
        review=runner.read(self.refs["review"]["path"]);review["spec_sha256"]=self.refs["spec"]["sha256"]
        self.add_ref("review",review)
        config=runner.read(self.config);config["inputs"]=self.refs;runner.write(self.config,config)
        with self.assertRaisesRegex(ValueError,"finite and positive"):
            runner.run(self.config,"preflight")

    def test_unpublished_parent_stays_in_denominator_and_does_not_break_packet_builder(self):
        spec=runner.read(self.refs["spec"]["path"])
        spec["detailed_rubrics"]["rubrics"]=spec["detailed_rubrics"]["rubrics"][:1]
        self.add_ref("spec",spec)
        review=runner.read(self.refs["review"]["path"])
        review["spec_sha256"]=self.refs["spec"]["sha256"]
        review["parents"].pop("P2")
        self.add_ref("review",review)
        config=runner.read(self.config);config["inputs"]=self.refs;runner.write(self.config,config)
        with patch.object(runner.subprocess,"run",return_value=self.response):
            value=runner.run(self.config,"run")
        self.assertEqual(value["parents_total"],2)
        self.assertEqual(value["unknown"],1)
        packets=runner.read(self.base/"run/review-packets.json")
        self.assertFalse(packets[0]["send_to_model"])

    def test_entry_binding_is_checked(self):
        review=runner.read(self.refs["review"]["path"]);review["entry"]="another.html"
        self.add_ref("review",review)
        config=runner.read(self.config);config["inputs"]=self.refs;runner.write(self.config,config)
        with self.assertRaisesRegex(ValueError,"Review entry"):
            runner.run(self.config,"preflight")

    def test_concurrent_same_work_does_not_double_execute(self):
        work=self.base/"run";work.mkdir()
        with (work/".pipeline.lock").open("a") as handle:
            runner.fcntl.flock(handle,runner.fcntl.LOCK_EX|runner.fcntl.LOCK_NB)
            with patch.object(runner.subprocess,"run") as process:
                with self.assertRaisesRegex(ValueError,"already being processed"):
                    runner.run(self.config,"run")
            process.assert_not_called()


if __name__ == "__main__":
    unittest.main()

"""Japanese Listing import, evidence isolation, validation and report regressions."""

import contextlib
import copy
from hashlib import sha256
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1] / "skills/amazon-jp-listing"
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


imports = module("jp_imports_under_test", "import_keywords.py")
keywords = module("jp_keywords_under_test", "keyword_quality.py")
quality = module("jp_quality_under_test", "listing_quality.py")
renderer = module("jp_renderer_under_test", "render_listing.py")
environment = module("jp_environment_under_test", "listing_environment.py")
backend = module("jp_backend_under_test", "backend_cli.py")


def write(run, name, value):
    path = run / name
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def jp_fixture():
    """Synthetic inputs validate software behavior; they are not product evidence."""
    profile = {
        "schema_version": "2.1", "site": "JP",
        "listing_language": "Japanese", "listing_language_code": "ja", "brand": "テスト",
        "category": "文具収納", "product_identity": {
            "original_name": "测试笔筒", "canonical_name": "ペン立て", "protected_terms": ["ペン立て"]},
        "facts": [{"fact_id": "material", "field": "material", "value": "ステンレス",
                   "status": "confirmed", "source_ref": "synthetic-test:material"}],
        "measurements": [{"measurement_id": "height", "kind": "length", "subject": "product",
                          "label": "height", "value": "15", "unit": "cm", "source_ref": "synthetic-test:drawing"}],
        "images": [{"image_id": "photo", "source": "synthetic-test:photo", "applies_to": ["all"]}],
        "forbidden_terms": [], "intent_map": [{"relation": "product_type", "expression": "文具",
                                               "fact_ids": [], "applies_to": ["all"]}]}
    profile = quality.normalize_profile(profile)
    claims = [{"field": field, "fact_ids": ["material"],
               "measurement_ids": ["height"] if field == "description" else []} for field in quality.FRONT_FIELDS]
    listing = {
        "schema_version": "2.1", "site": "JP", "listing_language": "Japanese",
        "listing_language_code": "ja", "brand_name": "テスト", "title": "テスト ペン立て ステンレス製",
        "item_highlight": "文具をまとめて収納できるペン立てです。",
        "bullets": ["【素材】ステンレス製の本体です。", "【収納】文具をまとめて収納できます。",
                    "【設置】設置場所の寸法をご確認ください。", "【形状】写真で本体の形状をご確認ください。",
                    "【確認】ご購入前に仕様をご確認ください。"],
        "description": "ステンレス製のペン立てです。高さは15 cmです。", "search_terms": "文具収納",
        "claims": claims, "excluded_claims": [],
        "attribute_suggestions": [{"attribute": "material", "value": "ステンレス", "fact_ids": ["material"]}],
        "buyer_question_coverage": [{"question": question, "status": status, "location": location,
                                     "source": "local_editorial"} for question, status, location in [
            ("素材は何ですか？", "covered", "标题与描述"), ("高さは？", "covered", "描述"),
            ("何に使いますか？", "covered", "Highlight"), ("お手入れ方法は？", "not_claimed", "缺资料"),
            ("付属品は？", "not_claimed", "缺资料"), ("屋外で使えますか？", "not_claimed", "缺资料")]],
        "image_plan": [], "a_plus_plan": []}
    def plan(pid, role, number):
        return {"plan_id": pid, "role": role, "applies_to": ["all"],
                "image": "图1（主图）" if role == "main" else "图%d（产品展示）" % number,
                "module": "模块%d：产品信息" % number,
                "asset_type": "image", "direction": "使用测试素材展示产品，不代表真实商品已审核。",
                "buyer_question": "材质与形状是什么？", "selling_point": "测试材质", "visual_evidence": "测试素材",
                "scene_intent": "文具收纳", "overlay_text": "" if role == "main" else "ステンレス製",
                "fact_ids": ["material"], "measurement_ids": [], "source_image_ids": ["photo"],
                "body_refs": ["description"], "mobile_check": "检查小屏文字", "production_notes": "仅为软件测试数据"}
    listing["image_plan"] = [plan("main", "main", 1)] + [plan("secondary-%d" % n, "secondary", n) for n in range(2, 8)]
    listing["a_plus_plan"] = [plan("aplus-%d" % n, "aplus", n) for n in range(1, 6)]
    return profile, listing


def jp_compatibility_fixture(models_per_group=18):
    """Synthetic long lists cover omissions, suffixes, scope and payload preservation."""
    profile, listing = jp_fixture()
    numbers = range(5000, 5000 + models_per_group)
    groups = [["HD-%dA" % n for n in numbers] + ["HD-5016E4"],
              ["HD-RX%d" % n for n in numbers],
              ["HD-RXT%dE9" % n for n in numbers]]
    for index, models in enumerate(groups):
        fid = "fit-%d" % index
        profile["facts"].append({"fact_id": fid, "field": "compatible_models", "value": models,
                                  "group_label": "测试分组%d" % index, "status": "confirmed",
                                  "source_ref": "synthetic-test:compatibility-%d" % index})
        listing["bullets"][index] = "【交換フィルター・対応機種%d】" % (index + 1) + "、".join(models)
        listing["claims"][index + 2]["fact_ids"].append(fid)
    listing["bullets"][3] = "【ペン立て・仕様】ステンレス製。高さ15 cm。"
    listing["claims"][5]["measurement_ids"] = ["height"]
    return profile, listing, groups


class JapaneseListingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.run = self.root / "run"
        environment.init_run(self.run)
        self.profile, self.listing = jp_fixture()
        write(self.run, "01_product_profile.json", self.profile)
        self.csv = self.root / "keywords-JP.csv"
        self.csv.write_text("日文关键词,易逊月搜索量,易逊流量占比,全部来源\n"
                            "ペン立て,0,0%,Amazon联想\n文具収納,,,官网原词\n"
                            "鉄製 ペン立て,50,,Amazon联想\n犬用 ドア,100,,Amazon联想\n", encoding="utf-8-sig")

    def invoke(self, script, *args):
        return subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)], capture_output=True, text=True)

    def import_and_classify(self):
        imported = self.invoke("import_keywords.py", "--files", self.csv, "--run-dir", self.run)
        self.assertEqual(imported.returncode, 0, imported.stderr)
        keywords.prepare(self.run)
        groups = {}
        decisions = [("ペン立て", "eligible", "identity"), ("文具収納", "eligible", "synonym"),
                     ("鉄製 ペン立て", "deferred", "unknown_fact"), ("犬用 ドア", "excluded", "product_mismatch")]
        for index, (word, decision, code) in enumerate(decisions):
            groups["intent-%d" % index] = {
                "keywords": [word], "decision": decision, "reason_code": code, "reason": "按合成测试的产品身份与材质核对完整意图。",
                "query_intent": word, "evidence": "synthetic-test:identity-and-material", "role": "identity",
                "label": "relevant", "fact_ids": [], "measurement_ids": [], "identity_basis": decision == "eligible",
                "applies_to": ["all"], "promotion_condition": "取得铁材质证明后重新评估" if decision == "deferred" else ""}
        path = write(self.run, "03_keyword_groups.json", {"reviewer": "synthetic-test-reviewer", "groups": groups})
        self.assertEqual(keywords.apply_groups(self.run, path)["unreviewed"], 0)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(keywords.main(["export", "--run-dir", str(self.run)]), 0)
        write(self.run, "05_title_keywords.json", {
            "title_keywords": {"high": ["ペン立て"], "relevant": ["文具収納"]}, "protected_terms": ["ペン立て"],
            "field_strategy": [{"target": "single", "title": "保留ペン立て，词表搜索量为0；其他词无指标。",
                                "item_highlight": "数量缺资料，未写几件装；仅写已确认的文具用途。",
                                "bullet_openings": ["素材／ペン立て", "文具収納", "設置／ペン立て", "形状／ペン立て", "確認／ペン立て"],
                                "specifications": "软件测试夹具，材质在第一点，尺寸在描述；本例未通过语义布局复审。", "exceptions": []}],
            "placement_plan": [{"keyword": "ペン立て", "target_field": "title", "applies_to": ["all"], "reason": "保留商品身份"},
                               {"keyword": "文具収納", "target_field": "search_terms", "applies_to": ["all"], "reason": "相关别称"}]})
        write(self.run, "listing.json", self.listing)

    def import_device_keywords(self):
        self.csv.write_text("日文关键词,全部来源\nHD-500A フィルター,官网\n"
                            "hd-rx520e8 交換用,Amazon联想\nH060518 H011500 フィルター,竞品反查\n"
                            "HD-500A,官网\nAHD-D9K-W,官网\nHD-900A 非対応,官网\n"
                            "HD-RXT521E9,Amazon联想\n", encoding="utf-8-sig")
        result = self.invoke("import_keywords.py", "--files", self.csv, "--run-dir", self.run)
        self.assertEqual(result.returncode, 0, result.stderr)
        raw = json.loads((self.run / "02_kw_raw.json").read_text())
        # Semantic fixture assignments, never a production prefix classifier.
        assignments = keywords.identifier_template(self.profile, raw, json.loads(quality.POLICY_PATH.read_text()))
        roles = {"HD-500A": "compatible_model", "HD-RX520E8": "compatible_model",
                 "H060518": "product_part", "H011500": "product_part", "AHD-D9K-W": "compatible_model",
                 "HD-900A": "other", "HD-RXT521E9": "compatible_model"}
        for record in assignments["records"]:
            record.update(role=roles[record["identifier"]], reason="synthetic-test: given row identifies this role")
        write(self.run, "02_identifier_roles.json", assignments)
        return raw

    def test_given_keywords_register_device_models_without_external_confirmation(self):
        raw = self.import_device_keywords()
        raw_before = (self.run / "02_kw_raw.json").read_bytes()
        profile = copy.deepcopy(self.profile)
        profile["facts"].append({"fact_id": "pending-fit", "field": "compatible_models", "value": [],
                                  "status": "unknown", "source_ref": "缺少单独的说明书"})
        write(self.run, "01_product_profile.json", profile)
        decisions = keywords.prepare(self.run)
        updated = json.loads((self.run / "01_product_profile.json").read_text())
        fact = next(f for f in updated["facts"] if f["fact_id"] == "trusted-keyword-models")
        self.assertEqual(fact["value"], ["HD-500A", "HD-RX520E8", "AHD-D9K-W", "HD-RXT521E9"])
        self.assertEqual(fact["confirmation_basis"], "user_provided_keywords")
        self.assertEqual(fact["keyword_source_positions"]["HD-500A"], [0, 3])
        self.assertEqual(raw["keywords"][3]["source"]["row"], 5)
        self.assertEqual(next(f for f in updated["facts"] if f["fact_id"] == "pending-fit")["status"], "confirmed")
        self.assertEqual((self.run / "02_kw_raw.json").read_bytes(), raw_before)
        records = {r["keyword"]: r for r in decisions["records"]}
        self.assertEqual(records["hd-rx520e8 交換用"]["decision"], "eligible")
        self.assertEqual(records["H060518 H011500 フィルター"]["decision"], None)
        self.assertEqual(records["HD-900A 非対応"]["decision"], None)

    def test_given_models_cannot_disappear_by_omitting_profile_compatibility_field(self):
        raw = self.import_device_keywords()
        keywords.prepare(self.run)
        profile = json.loads((self.run / "01_product_profile.json").read_text())
        profile["facts"] = [f for f in profile["facts"] if f["field"] != "compatible_models"]
        write(self.run, "01_product_profile.json", profile)
        result = keywords.check_run(self.run, require_exports=False, downstream=False)
        self.assertIn("trusted_keyword_model_missing", {i["code"] for i in result["issues"]})
        issues = [i for i in result["issues"] if i["code"] == "trusted_keyword_model_missing"]
        self.assertEqual(len(issues), 4)

    def test_given_models_are_required_in_bullets_and_complete_when_listed(self):
        self.import_device_keywords()
        keywords.prepare(self.run)
        profile = json.loads((self.run / "01_product_profile.json").read_text())
        self.assertIn("compatibility_model_missing", {i["code"] for i in quality.check_local(profile, self.listing)})
        self.listing["bullets"][0] = "【対応機種①】HD-500A、AHD-D9K-W。"
        self.listing["bullets"][1] = "【対応機種②】HD-RX520E8、HD-RXT521E9。"
        for claim in self.listing["claims"]:
            if claim["field"] in ("bullets[0]", "bullets[1]"):
                claim["fact_ids"].append("trusted-keyword-models")
        self.assertFalse([i for i in quality.check_local(profile, self.listing) if i["severity"] == "error"])

    def test_register_models_repairs_old_deferrals_and_preserves_initial_history(self):
        raw = self.import_device_keywords()
        records = [keywords.draft(r, "raw") for r in keywords.source_records(raw)]
        for record in records:
            record.update(initial_decision="deferred", decision="deferred", reason_code="unknown_fact", reason="旧结论：缺官网核验")
        bound = keywords.fingerprints(self.run, (keywords.PROFILE, keywords.RAW))
        write(self.run, "03_keyword_decisions.json", {"keyword_schema_version": "1.1", "source_fingerprints": bound,
              "bound_facts": keywords.fact_snapshot(self.profile), "records": records, "supplemental_terms": []})
        execution = self.invoke("keyword_quality.py", "register-models", "--run-dir", self.run)
        self.assertEqual(execution.returncode, 0, execution.stderr)
        result = json.loads(execution.stdout)
        current = json.loads((self.run / "03_keyword_decisions.json").read_text())
        repaired = current["records"][0]
        self.assertTrue(result["exports_need_refresh"])
        self.assertEqual((repaired["initial_decision"], repaired["decision"]), ("deferred", "eligible"))
        self.assertTrue(repaired["resolution"])
        self.assertEqual(repaired["initial_reason"], "旧结论：缺官网核验")
        self.assertEqual(current["source_fingerprints"], keywords.fingerprints(self.run, (keywords.PROFILE, keywords.RAW)))
        before = (self.run / "01_product_profile.json").read_bytes()
        self.assertFalse(keywords.register_models(self.run)["profile_changed"])
        self.assertEqual((self.run / "01_product_profile.json").read_bytes(), before)

    def test_register_models_preserves_concrete_input_conflicts(self):
        self.import_device_keywords()
        keywords.prepare(self.run)
        decisions = json.loads((self.run / "03_keyword_decisions.json").read_text())
        decisions["records"][0].update(decision="excluded", reason_code="fact_conflict", fact_ids=["material"],
                                       reason="合成测试：本品资料存在明确冲突", resolution="按具体冲突保留问题")
        decisions["records"][1].update(decision="deferred", reason_code="identity_conflict", reason="合成测试：身份冲突",
                                       promotion_condition="解决具体身份冲突", resolution="按身份冲突保留问题")
        original = copy.deepcopy(decisions["records"][:2])
        write(self.run, "03_keyword_decisions.json", decisions)
        keywords.register_models(self.run)
        current = json.loads((self.run / "03_keyword_decisions.json").read_text())
        self.assertEqual(current["records"][:2], original)

    def test_negation_is_resolved_per_model_instead_of_per_keyword_row(self):
        raw = {"source_kind": "user_spreadsheets", "keywords": [{"keyword": "PX-21対応、PX-22非対応"}]}
        profile = copy.deepcopy(self.profile)
        profile["facts"].append({"fact_id": "fit", "field": "compatible_models", "value": ["PX-21", "PX-22"],
                                  "status": "confirmed", "source_ref": "synthetic:roles"})
        policy = json.loads(quality.POLICY_PATH.read_text())
        assignments = keywords.identifier_template(profile, raw, policy)
        self.assertTrue(all(r["role"] == "pending" for r in assignments["records"]))
        for record in assignments["records"]:
            record.update(role="compatible_model" if record["identifier"] == "PX-21" else "other",
                          reason="原词逐对象含义：PX-21适配，非対応仅修饰PX-22")
        inventory = keywords.collect_models(profile, raw, policy, assignments)
        self.assertFalse(inventory["issues"], inventory["issues"])
        self.assertEqual(inventory["models"], ["PX-21"])
        self.assertEqual(inventory["negative_rows"], [0])

    def test_trusted_models_cannot_be_parked_pending_for_missing_website_proof(self):
        raw = self.import_device_keywords()
        decisions = keywords.prepare(self.run)
        profile = json.loads((self.run / "01_product_profile.json").read_text())
        decisions["records"][0].update(decision="deferred", reason_code="unknown_fact", reason="没有官网二次核验",
                                       promotion_condition="找到说明书", resolution="错误地要求额外证明")
        result = keywords.check_decisions(profile, raw, decisions, keywords.fingerprints(self.run, (keywords.PROFILE, keywords.RAW)),
                                          json.loads((self.run / "02_identifier_roles.json").read_text()))
        self.assertIn("trusted_model_quarantined", {i["code"] for i in result["issues"]})

    def test_supplied_attribute_words_do_not_need_duplicate_product_documents(self):
        self.import_and_classify()
        decisions = json.loads((self.run / "03_keyword_decisions.json").read_text())
        record = decisions["records"][1]
        record.update(role="attribute", reason_code="attribute", identity_basis=False, fact_ids=[], measurement_ids=[])
        result = keywords.check_decisions(self.profile, json.loads((self.run / "02_kw_raw.json").read_text()), decisions,
                                          keywords.fingerprints(self.run, (keywords.PROFILE, keywords.RAW)))
        self.assertNotIn("keyword_attribute_evidence", {i["code"] for i in result["issues"]})
        self.assertNotIn("keyword_evidence", {i["code"] for i in result["issues"]})

    def test_identifier_roles_depend_on_context_not_prefix_or_digit_shape(self):
        raw = {"source_kind": "user_spreadsheets", "keywords": [
            {"keyword": "PX-21 交換インク"}, {"keyword": "PX-22 対応 紙パック"},
            {"keyword": "7100 対応 替刃"}, {"keyword": "30m 2巻"},
            {"keyword": "ケアボトル 対応 詰め替え"}, {"keyword": "Maker Pro 500 対応 消耗品"}]}
        policy = json.loads(quality.POLICY_PATH.read_text())
        annotations = keywords.identifier_template(self.profile, raw, policy)
        self.assertTrue(all(r["role"] == "pending" for r in annotations["records"]))
        self.assertEqual(keywords.collect_models(self.profile, raw, policy)["models"], [])
        roles = {"PX-21": "product_part", "PX-22": "compatible_model", "7100": "compatible_model",
                 "30M": "other", "2": "other"}
        annotations["records"] = [dict(r, role=roles[r["identifier"]], reason="fixture: semantic role")
                                  for r in annotations["records"] if r["identifier"] != "500"]
        annotations["records"] += [
            {"identifier": "ケアボトル", "role": "compatible_model", "source_positions": [4], "reason": "fixture: container name"},
            {"identifier": "Maker Pro 500", "role": "compatible_model", "source_positions": [5], "reason": "fixture: complete named target"}]
        found = keywords.collect_models(self.profile, raw, policy, annotations)
        self.assertFalse(found["issues"], found["issues"])
        self.assertEqual(found["models"], ["PX-22", "7100", "ケアボトル", "MAKER PRO 500"])
        self.assertEqual(found["part_numbers"], ["PX-21"])

    def test_explicit_product_fields_support_named_and_numeric_model_roles(self):
        raw = {"source_kind": "user_spreadsheets", "keywords": [{"keyword": "1234 交換用"}, {"keyword": "ケアボトル 対応"}]}
        profile = copy.deepcopy(self.profile)
        profile["facts"] += [{"field": "part_number", "value": "1234"},
                             {"field": "compatible_models", "value": ["ケアボトル"]}]
        found = keywords.collect_models(profile, raw, json.loads(quality.POLICY_PATH.read_text()))
        self.assertEqual(found["part_numbers"], ["1234"])
        self.assertEqual(found["models"], ["ケアボトル"])
        self.assertFalse(found["issues"])
        annotations = keywords.identifier_template(profile, raw, json.loads(quality.POLICY_PATH.read_text()))
        profile["facts"][-1]["field"] = "product_model"
        changed = keywords.collect_models(profile, raw, json.loads(quality.POLICY_PATH.read_text()), annotations)
        self.assertIn("identifier_roles_stale", {i["code"] for i in changed["issues"]})

    def test_pending_roles_block_registration_without_guessing_or_mutating_facts(self):
        self.csv.write_text("キーワード\nPX-21 対応 紙パック\n", encoding="utf-8")
        raw = imports.build_import([self.csv], "JP")
        write(self.run, "02_kw_raw.json", raw)
        before = (self.run / "01_product_profile.json").read_bytes()
        decisions = keywords.prepare(self.run)
        self.assertIsNone(decisions["records"][0]["decision"])
        self.assertEqual((self.run / "01_product_profile.json").read_bytes(), before)
        result = self.invoke("keyword_quality.py", "register-models", "--run-dir", self.run)
        self.assertEqual(result.returncode, 1)
        self.assertIn("identifier_role_pending", {i["code"] for i in json.loads(result.stdout)["issues"]})
        roles = json.loads((self.run / "02_identifier_roles.json").read_text())
        roles["records"][0].update(role="compatible_model", reason="原词明确指适配设备")
        write(self.run, "02_identifier_roles.json", roles)
        self.assertEqual(keywords.register_models(self.run)["status"], "passed")
        profile = json.loads((self.run / "01_product_profile.json").read_text())
        self.assertEqual(profile["facts"][-1]["value"], ["PX-21"])

    def test_missing_stale_or_invented_identifier_records_are_reported(self):
        raw = self.import_device_keywords()
        roles = json.loads((self.run / "02_identifier_roles.json").read_text())
        policy = json.loads(quality.POLICY_PATH.read_text())
        roles["records"].pop(0)
        self.assertIn("identifier_role_missing", {i["code"] for i in keywords.collect_models(self.profile, raw, policy, roles)["issues"]})
        roles["records"].append({"identifier": "INVENTED-123", "role": "compatible_model", "source_positions": [0], "reason": "fixture"})
        self.assertIn("identifier_not_in_source", {i["code"] for i in keywords.collect_models(self.profile, raw, policy, roles)["issues"]})
        raw["keywords"][0]["keyword"] += "変更"
        self.assertIn("identifier_roles_stale", {i["code"] for i in keywords.collect_models(self.profile, raw, policy, roles)["issues"]})

    def test_deleting_bound_roles_cannot_bypass_named_target_registration(self):
        self.csv.write_text("キーワード\nケアボトル 対応 詰め替え\n", encoding="utf-8")
        raw = imports.build_import([self.csv], "JP")
        write(self.run, "02_kw_raw.json", raw)
        keywords.prepare(self.run)
        roles = json.loads((self.run / "02_identifier_roles.json").read_text())
        roles["records"] = [{"identifier": "ケアボトル", "role": "compatible_model", "source_positions": [0], "reason": "fixture: supplied container name"}]
        write(self.run, "02_identifier_roles.json", roles)
        keywords.register_models(self.run)
        (self.run / "02_identifier_roles.json").unlink()
        self.assertIn("identifier_roles_missing", {i["code"] for i in keywords.check_run(self.run, False, False)["issues"]})

    def test_nonstandard_identifier_forms_are_required_intact_in_bullets(self):
        for model in ("7100", "Maker Pro 500", "ケアボトル", "X.2/Pro+"):
            with self.subTest(model=model):
                profile = copy.deepcopy(self.profile)
                profile["facts"].append({"fact_id": "fit", "field": "compatible_models", "value": [model],
                                         "status": "confirmed", "source_ref": "synthetic-test:user-keywords"})
                listing = copy.deepcopy(self.listing)
                self.assertIn("compatibility_model_missing", {i["code"] for i in quality.check_local(profile, listing)})
                listing["bullets"][0] = "【対応対象】" + model + "。"
                for claim in listing["claims"]:
                    if claim["field"] == "bullets[0]":
                        claim["fact_ids"].append("fit")
                self.assertFalse([i for i in quality.check_local(profile, listing) if i["severity"] == "error"])

    def test_role_changes_remove_stale_derived_models_and_reopen_affected_terms(self):
        self.import_device_keywords()
        keywords.prepare(self.run)
        roles = json.loads((self.run / "02_identifier_roles.json").read_text())
        for record in roles["records"]:
            if record["identifier"] == "HD-500A":
                record.update(role="product_part", reason="fixture: context corrected to own part")
        write(self.run, "02_identifier_roles.json", roles)
        self.assertIn("identifier_roles_unbound", {i["code"] for i in keywords.check_run(self.run, False, False)["issues"]})
        keywords.register_models(self.run)
        profile = json.loads((self.run / "01_product_profile.json").read_text())
        self.assertNotIn("HD-500A", profile["facts"][-1]["value"])
        records = json.loads((self.run / "03_keyword_decisions.json").read_text())["records"]
        self.assertIsNone(records[0]["decision"])
        self.assertEqual(records[0]["initial_decision"], "eligible")

    def test_specification_and_general_consumables_do_not_require_model_lists(self):
        for basis in ("specification", "none", "model"):
            with self.subTest(basis=basis):
                profile = dict(self.profile, compatibility_basis=basis, compatibility_reason="synthetic-test: product selection context")
                codes = {i["code"] for i in quality.check_local(profile, self.listing)}
                if basis == "model":
                    self.assertIn("compatibility_unconfirmed", codes)
                else:
                    self.assertNotIn("compatibility_unconfirmed", codes)
                    self.assertFalse([i for i in quality.check_local(profile, self.listing) if i["severity"] == "error"])

    def test_import_uses_headers_with_arbitrary_filenames(self):
        filenames = ["客户随手命名-2026.csv", "any consumables export.csv"]
        imported = []
        for filename in filenames:
            path = self.root / filename
            path.write_text("検索キーワード,月間検索数\n掃除クロス,500\n", encoding="utf-8")
            data = imports.build_import([path], "JP")
            imported.append([(r["keyword"], r["monthly_searches"]) for r in data["keywords"]])
            self.assertEqual(data["source_files"][0]["filename"], filename)
        self.assertEqual(imported, [[("掃除クロス", 500)]] * 2)

    def test_initialization_is_jp_offline_and_refuses_overwrite(self):
        qa = json.loads((self.run / "06_qa.json").read_text())
        self.assertEqual((qa["site"], qa["status"], qa["reason_code"]), ("JP", "skipped", "rufus_us_only"))
        with self.assertRaises(FileExistsError):
            environment.init_run(self.run)

    def test_grouped_inputs_are_rejected_before_backend_or_report_generation(self):
        for extra in ({"listing_mode": "family", "variants": []}, {"parent": {}},
                      {"shared_content": {}}, {"image_sets": {}},
                      {"variants": []}, {"title_template": "ペン立て"}):
            with self.subTest(extra=extra):
                listing = dict(self.listing, **extra)
                self.assertIn("single_product_only", {i["code"] for i in quality.check_local(self.profile, listing)})
                with self.assertRaises(ValueError):
                    quality.build_payloads(self.profile, listing)
                with self.assertRaises(ValueError):
                    renderer.render_listing(self.profile, listing)
                with patch.object(quality.backend_cli, "run_cli", side_effect=AssertionError("no request for grouped input")):
                    self.assertEqual(quality.run_backend(self.profile, listing)["status"], "failed")
        with self.assertRaises(ValueError):
            quality.normalize_profile(dict(self.profile, variants=[]))

    def test_single_product_media_counts_are_checked_without_grouping_fields(self):
        self.assertNotIn("image_sets", self.listing)
        self.assertFalse([i for i in quality.check_local(self.profile, self.listing) if i["severity"] == "error"])
        self.listing["image_plan"].pop()
        self.assertIn("image_count", {i["code"] for i in quality.check_local(self.profile, self.listing)})
        self.listing["a_plus_plan"][0]["asset_type"] = "text"
        self.assertIn("aplus_image_count", {i["code"] for i in quality.check_local(self.profile, self.listing)})

    def test_direct_backend_rejects_grouped_input_before_cli_setup(self):
        config = write(self.run, "synthetic-config.json", {"backend_url": "https://example.invalid", "backend_token": "synthetic-test-token"})
        grouped = write(self.run, "grouped.json", {"variants": []})
        with patch.object(backend, "select_cli", side_effect=AssertionError("must reject before downloading CLI")):
            result = backend.run_cli("validate", site="JP", listing_file=grouped, config=config)
        self.assertEqual(result["error_code"], "single_product_only")
        self.assertIsNone(result["exit_code"])

    def test_single_backend_payload_and_cache_invalidate_when_copy_changes(self):
        payloads = quality.build_payloads(self.profile, self.listing)
        self.assertEqual([p["target"] for p in payloads], ["single"])
        response = {"exit_code": 0, "response": {"ok": True, "errors": []}}
        with patch.object(quality.backend_cli, "run_cli", return_value=response) as call:
            first = quality.run_backend(self.profile, self.listing)
            self.assertEqual(call.call_count, 1)
        with patch.object(quality.backend_cli, "run_cli", side_effect=AssertionError("reuse unchanged copy")):
            reused = quality.run_backend(self.profile, self.listing, previous=first)
            self.assertTrue(reused["records"][0]["reused"])
        self.listing["description"] += "仕様をご確認ください。"
        with patch.object(quality.backend_cli, "run_cli", return_value=response) as call:
            changed = quality.run_backend(self.profile, self.listing, previous=first)
            self.assertEqual(call.call_count, 1)
            self.assertFalse(changed["records"][0]["reused"])

    def test_current_keyword_headers_zero_missing_and_extra_source_columns(self):
        data = imports.build_import([self.csv], "JP")
        self.assertEqual(data["import_counts"]["raw_records"], 4)
        self.assertEqual(data["keywords"][0]["monthly_searches"], 0)
        self.assertEqual(data["keywords"][0]["traffic_percentage"], 0)
        self.assertIsNone(data["keywords"][1]["monthly_searches"])
        self.assertTrue(any(c["header"] == "全部来源" and c["value"] == "Amazon联想" for c in data["keywords"][0]["raw_cells"]))
        self.assertEqual(data["keywords"][0]["source"]["row"], 2)

    def test_xlsx_import_retains_more_than_150_rows_and_duplicate_positions(self):
        path = self.root / "seed-keywords.xlsx"
        values = [["日文关键词", "易逊月搜索量", "全部来源"]] + [["ペン立て", str(n), "Amazon联想"] for n in range(161)]
        rows = []
        for row_number, row in enumerate(values, 1):
            cells = ['<c r="%s%d" t="inlineStr"><is><t>%s</t></is></c>' % (letter, row_number, escape(value))
                     for letter, value in zip("ABC", row)]
            rows.append('<row r="%d">%s</row>' % (row_number, "".join(cells)))
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("xl/workbook.xml", '<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="关键词" sheetId="1" r:id="rId1"/></sheets></workbook>')
            archive.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
            archive.writestr("xl/worksheets/sheet1.xml", '<worksheet><sheetData>%s</sheetData></worksheet>' % "".join(rows))
        data = imports.build_import([path], "JP")
        self.assertEqual(data["import_counts"], {"files": 1, "raw_records": 161, "unique": 1, "duplicates": 160})
        self.assertEqual(len(data["raw"]["keyword_data"][0]["source_positions"]), 161)
        self.assertIsNone(data["raw"]["keyword_data"][0]["monthly_searches"])
        self.assertIn("metric_conflict", {x["code"] for x in data["import_issues"]})

    def test_default_jp_import_site_mismatch_warning_and_snapshot_protection(self):
        wrong = self.root / "keywords-US.csv"
        wrong.write_bytes(self.csv.read_bytes())
        result = self.invoke("import_keywords.py", "--files", wrong, "--run-dir", self.run)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("filename_site_mismatch", json.loads(result.stdout)["issue_counts"])
        self.assertNotEqual(self.invoke("import_keywords.py", "--files", self.csv, "--run-dir", self.run).returncode, 0)
        self.assertNotEqual(self.invoke("import_keywords.py", "--files", self.csv, "--site", "US", "--run-dir", self.run).returncode, 0)

    def test_keyword_pools_and_deferred_terms_are_isolated_from_copy(self):
        self.import_and_classify()
        stage = keywords.check_run(self.run)
        self.assertEqual(stage["status"], "passed", stage["issues"])
        self.listing["search_terms"] += " 鉄製 ペン立て"
        write(self.run, "listing.json", self.listing)
        self.assertEqual(keywords.check_run(self.run)["status"], "failed")

    def test_changed_facts_invalidate_the_bound_keyword_review(self):
        self.import_and_classify()
        self.profile["facts"][0]["value"] = "鉄"
        write(self.run, "01_product_profile.json", self.profile)
        self.assertNotEqual(keywords.check_run(self.run)["status"], "passed")

    def test_jp_local_checks_and_utf8_budget(self):
        issues = quality.check_local(self.profile, self.listing, json.loads((self.run / "06_qa.json").read_text()))
        self.assertFalse([i for i in issues if i["severity"] == "error"], issues)
        self.listing["search_terms"] = "語" * 167
        self.assertIn("search_bytes", {i["code"] for i in quality.check_local(self.profile, self.listing)})
        self.profile["site"] = "US"
        with self.assertRaises(ValueError):
            quality.normalize_profile(self.profile)

    def test_japanese_pack_counts_match_facts_and_require_references(self):
        for unit in ("枚", "個", "本", "袋", "巻", "組", "点", "箱", "カートン"):
            with self.subTest(unit=unit):
                profile = copy.deepcopy(self.profile)
                profile["facts"].append({"fact_id": "pack", "field": "quantity", "value": 2, "count_unit": unit,
                                          "status": "confirmed", "source_ref": "synthetic:pack"})
                listing = copy.deepcopy(self.listing)
                listing["item_highlight"] = "２" + unit + "入り"
                self.assertIn("quantity_unreferenced", {i["code"] for i in quality.check_local(profile, listing)})
                next(c for c in listing["claims"] if c["field"] == "item_highlight")["fact_ids"].append("pack")
                self.assertFalse([i for i in quality.check_local(profile, listing) if i["severity"] == "error"])
                listing["item_highlight"] = "３" + unit + "セット"
                self.assertIn("quantity_unregistered", {i["code"] for i in quality.check_local(profile, listing)})

    def test_japanese_primary_and_accessory_counts_keep_their_units_and_references(self):
        profile = copy.deepcopy(self.profile)
        profile["facts"] += [
            {"fact_id": "pack", "field": "quantity", "value": 2, "count_unit": "枚", "status": "confirmed", "source_ref": "synthetic:pack"},
            {"fact_id": "extra", "field": "accessory_count", "value": 1, "count_unit": "個", "status": "confirmed", "source_ref": "synthetic:pack"}]
        listing = copy.deepcopy(self.listing)
        listing["item_highlight"] = "本体2枚入り、付属品1個入り"
        claim = next(c for c in listing["claims"] if c["field"] == "item_highlight")
        claim["fact_ids"] += ["pack", "extra"]
        self.assertFalse([i for i in quality.check_local(profile, listing) if i["severity"] == "error"])
        claim["fact_ids"].remove("extra")
        self.assertIn("quantity_unreferenced", {i["code"] for i in quality.check_local(profile, listing)})
        claim["fact_ids"].append("extra")
        listing["item_highlight"] = "本体2個入り"
        self.assertIn("quantity_unregistered", {i["code"] for i in quality.check_local(profile, listing)})
        listing["item_highlight"] = "3本の繊維を使用、型番PX-3は例示です"
        self.assertNotIn("quantity_unregistered", {i["code"] for i in quality.check_local(profile, listing)})

    def test_japanese_image_counts_reuse_the_corresponding_body_counts(self):
        profile = copy.deepcopy(self.profile)
        profile["facts"] += [
            {"fact_id": "pack", "field": "quantity", "value": 2, "count_unit": "枚", "status": "confirmed", "source_ref": "synthetic:pack"},
            {"fact_id": "extra", "field": "accessory_count", "value": 1, "count_unit": "個", "status": "confirmed", "source_ref": "synthetic:pack"}]
        listing = copy.deepcopy(self.listing)
        listing["item_highlight"] = "本体2枚入り、付属品1個入り"
        next(c for c in listing["claims"] if c["field"] == "item_highlight")["fact_ids"] += ["pack", "extra"]
        plan = listing["image_plan"][1]
        plan.update(overlay_text="本体２枚入り、付属品１個入り", body_refs=["item_highlight"])
        plan["fact_ids"] += ["pack", "extra"]
        self.assertFalse([i for i in quality.check_local(profile, listing) if i["severity"] == "error"])
        listing["item_highlight"] = "本体2枚入り"
        self.assertIn("plan_body_quantity", {i["code"] for i in quality.check_local(profile, listing)})

    def test_new_title_and_highlight_limits_count_spaces_and_fullwidth_once(self):
        for field, limit in (("title", 75), ("item_highlight", 125)):
            with self.subTest(field=field):
                listing = copy.deepcopy(self.listing)
                prefix = "ペン立て A Ｂ "
                listing[field] = prefix + "あ" * (limit - len(prefix))
                self.assertFalse(any(i["code"] == "field_length" for i in quality.check_local(self.profile, listing)))
                listing[field] += " "
                issues = quality.check_local(self.profile, listing)
                self.assertTrue(any(i["code"] == "field_length" and i["path"].endswith("." + field) for i in issues), issues)

    def test_title_starts_with_supplied_brand_and_complete_target_part(self):
        profile, listing = jp_fixture()
        profile["facts"].append({"fact_id": "target", "field": "target_part_number", "value": "PX-21A",
                                 "status": "confirmed", "source_ref": "synthetic:part"})
        for title, expected in (
            ("テスト PX-21A ペン立て", set()),
            ("PX-21A ペン立て テスト", {"title_brand_prefix"}),
            ("テスト ペン立て PX-21A", {"title_target_part_prefix"}),
            ("テスト PX-21AB ペン立て", {"title_target_part_prefix"}),
            ("テスト ペン立て", {"title_target_part_prefix"}),
        ):
            with self.subTest(title=title):
                listing["title"] = title
                codes = {issue["code"] for issue in quality.check_local(profile, listing) if issue["severity"] == "error"}
                self.assertEqual(codes, expected)
        profile["brand"] = listing["brand_name"] = None
        listing["title"] = "PX-21A ペン立て"
        self.assertFalse([issue for issue in quality.check_local(profile, listing) if issue["severity"] == "error"])

    def test_highlight_representative_count_uses_distinct_confirmed_device_models(self):
        profile, listing, groups = jp_compatibility_fixture()
        profile.update(compatibility_basis="model", compatibility_reason="synthetic: device model fit")
        first, second, third, fourth = groups[0][:4]
        for ids, expected_count in (
            ([first, second, third], None),
            ([first, first, second, "HD-9999"], 2),
            ([first, second, third, fourth], 4),
        ):
            with self.subTest(ids=ids):
                listing["item_highlight"] = "交換フィルター " + "・".join(ids) + "対応"
                issues = quality.check_local(profile, listing)
                counts = [issue for issue in issues if issue["code"] == "highlight_model_count"]
                if expected_count is None:
                    self.assertEqual(counts, [], issues)
                else:
                    self.assertEqual(len(counts), 1, issues)
                    self.assertIn("Found %d distinct confirmed model IDs" % expected_count, counts[0]["message"])
                    self.assertEqual(counts[0]["severity"], "warning")

    def test_cleaning_filter_category_uses_its_layout_without_changing_default(self):
        profile, listing, groups = jp_compatibility_fixture()
        profile.update(compatibility_basis="model", compatibility_reason="synthetic: device model fit")
        listing["item_highlight"] = "交換フィルター " + "・".join(groups[0][:4]) + "対応"
        listing["bullets"][2] = "対応機種：" + "・".join(groups[2][1:])
        listing_path = write(self.run, "listing.json", listing)
        policy = quality.load_json(quality.POLICY_PATH)
        default_rules = quality.rules_fingerprint(policy)
        for category, uses_default in (("加湿网", True), ("吸尘器滤网", False), ("扫地机滤网", False)):
            with self.subTest(category=category):
                profile["category"] = category
                profile_path = write(self.run, "01_product_profile.json", profile)
                review = quality.make_review_template(profile_path, listing_path)
                guidance = next(record["guidance"] for record in review["records"] if record["check"] == "field_layout")
                self.assertEqual("cleaning-filters.md" in guidance, not uses_default)
                self.assertEqual(review["rules_sha256"] == default_rules, uses_default)
                validation = quality.validate_bundle(profile, listing, review=review)
                codes = {issue["code"] for issue in validation["issues"]}
                self.assertEqual("highlight_model_count" in codes, uses_default)
                self.assertIn("compatibility_model_missing", codes)
                self.assertNotIn("review_rules_stale", codes)
                self.assertEqual(validation["evidence_fingerprints"]["rules_sha256"], review["rules_sha256"])

    def test_japanese_bullet_labels_preserve_latin_keyword_spelling(self):
        self.listing["bullets"][0] = "【Ag+ フィルター】表記の確認用ソフトウェアテストです。"
        self.assertNotIn("bullet_format", {i["code"] for i in quality.check_local(self.profile, self.listing)})

    def test_sop_colon_bullets_validate_render_and_preserve_upload_text(self):
        self.listing["bullets"] = [
            "ペン立て セット内容：本体の仕様をご確認ください。",
            "ペン立て 用途: 文具を収納するための製品です。",
            "ペン立て 素材：ステンレス製です。",
            "ペン立て 確認事項：写真で形状をご確認ください。",
            "Ag+ フィルター 表記：<script>bad()</script>はソフトウェアテスト用の文字列です。"]
        self.assertFalse([i for i in quality.check_local(self.profile, self.listing) if i["severity"] == "error"])
        payload = quality.build_payloads(self.profile, self.listing)[0]["payload"]
        self.assertEqual(payload["bullets"], self.listing["bullets"])
        doc, _ = renderer.render_listing(self.profile, self.listing, report_view=True)
        markdown, page = doc.result()
        self.assertIn('<strong class="k2">ペン立て セット内容：</strong>', page)
        self.assertIn('<strong class="k2">ペン立て 用途: </strong>', page)
        self.assertIn("&lt;script&gt;bad()&lt;/script&gt;", page)
        self.assertNotIn("<script>bad()</script>", page)
        self.assertIn("セット内容", markdown)

    def test_bullet_format_requires_both_a_short_heading_and_body(self):
        for text in ("説明だけの文章です。", "：本文です。", "用途：   ", "【用途】", "【】本文です。"):
            with self.subTest(text=text):
                listing = copy.deepcopy(self.listing)
                listing["bullets"][0] = text
                self.assertIn("bullet_format", {i["code"] for i in quality.check_local(self.profile, listing)})

    def test_regrouping_colon_bullets_preserves_all_models_within_full_text_limit(self):
        profile, listing, groups = jp_compatibility_fixture()
        listing["bullets"] = [bullet.replace("【", "", 1).replace("】", "：", 1) for bullet in listing["bullets"]]
        merged = copy.deepcopy(listing)
        merged["bullets"][0] = "対応機種：" + "、".join(groups[0] + groups[1])
        merged["claims"][2]["fact_ids"].append("fit-1")
        merged["bullets"][1] = "購入前の確認：本体の型番をご確認ください。"
        merged["claims"][3]["fact_ids"].remove("fit-1")
        merged_issues = quality.check_local(profile, merged)
        self.assertTrue(any(i["code"] == "bullets_length" and i["path"] == "listing.single.bullets[0]"
                            and i["severity"] == "error" for i in merged_issues), merged_issues)
        self.assertNotIn("compatibility_model_missing", {i["code"] for i in merged_issues})

        issues = quality.check_local(profile, listing)
        self.assertFalse([i for i in issues if i["severity"] == "error"], issues)
        text = " ".join(quality.build_payloads(profile, listing)[0]["payload"]["bullets"])
        self.assertTrue(all(model in text for group in groups for model in group))

    def test_colon_heading_appears_in_keyword_feedback(self):
        self.import_and_classify()
        self.listing["bullets"][0] = "ペン立て 素材：ステンレス製です。"
        write(self.run, "listing.json", self.listing)
        feedback = keywords.coverage(self.run)["targets"]["single"]["field_layout"]["bullet_openings"][0]
        self.assertEqual(feedback["heading"], "ペン立て 素材")
        self.assertIn("ペン立て", feedback["exact_keyword_hits"])

    def test_over_budget_compatibility_lists_fail_and_keep_full_draft(self):
        profile, listing, groups = jp_compatibility_fixture(models_per_group=60)
        self.assertGreater(sum(map(len, listing["bullets"])), 1250)
        self.assertTrue(all(len(b) > 250 for b in listing["bullets"][:3]))
        with patch.object(quality.backend_cli, "run_cli") as run_cli:
            result = quality.run_backend(profile, listing)
            run_cli.assert_not_called()
        self.assertEqual(result["status"], "failed")
        self.assertIn("bullets_length", {i["code"] for i in result["issues"]})
        doc, _ = renderer.render_listing(profile, listing, report_view=True)
        _, page = doc.result()
        for group in groups:
            for model_id in group:
                self.assertIn(model_id, page)

    def test_missing_model_is_not_satisfied_by_series_or_description_only(self):
        profile, listing, groups = jp_compatibility_fixture()
        missing = groups[1][-1]
        listing["bullets"][1] = listing["bullets"][1].replace(missing, "HD-RXシリーズなど")
        listing["description"] += "対応機種：" + missing
        issues = quality.check_local(profile, listing)
        self.assertTrue(any(i["code"] == "compatibility_model_missing" and missing in i["message"] for i in issues), issues)

    def test_complete_model_matching_preserves_suffixes_and_accepts_width_and_dashes(self):
        pattern = quality.model_pattern(["HD-5016E4"])
        for text in ("HD-5016E4", "ｈｄ－５０１６ｅ４", "HD‐5016E4"):
            self.assertTrue(pattern.search(text), text)
        for text in ("HD-5016", "HD-5016E40", "HD-5016E4-W", "HD-5016E4．W", "AHD-5016E4"):
            self.assertIsNone(pattern.search(text), text)
        profile, listing, _ = jp_compatibility_fixture()
        listing["bullets"][0] = listing["bullets"][0].replace("HD-5016E4", "HD-5016")
        self.assertIn("compatibility_model_missing", {i["code"] for i in quality.check_local(profile, listing)})

    def test_models_still_require_fact_references_within_length_limit(self):
        profile, listing, _ = jp_compatibility_fixture()
        for claim in listing["claims"]:
            claim["fact_ids"] = [fid for fid in claim["fact_ids"] if not fid.startswith("fit-")]
        codes = {i["code"] for i in quality.check_local(profile, listing)}
        self.assertIn("compatibility_unreferenced", codes)
        self.assertNotIn("bullets_length", codes)

    def test_overlapping_sources_do_not_require_repeating_the_same_model(self):
        profile, listing, groups = jp_compatibility_fixture()
        profile["facts"].append({"fact_id": "second-source", "field": "compatible_models", "value": groups[0][:2],
                                  "source_ref": "synthetic-test:second-source", "status": "confirmed"})
        self.assertFalse([i for i in quality.check_local(profile, listing) if i["severity"] == "error"])

    def test_full_bullet_character_boundary_includes_heading_and_spaces(self):
        profile, listing, _ = jp_compatibility_fixture()
        listing["bullets"][0] += "。" + "補" * (249 - len(listing["bullets"][0]))
        self.assertNotIn("bullets_length", {i["code"] for i in quality.check_local(profile, listing)})
        listing["bullets"][0] += " "
        issues = quality.check_local(profile, listing)
        self.assertTrue(any(i["code"] == "bullets_length" and i["path"] == "listing.single.bullets[0]"
                            and "251" in i["message"] for i in issues), issues)

    def test_compatibility_requires_confirmed_and_sourced_facts(self):
        for change, expected in (({"status": "unknown"}, "compatibility_unconfirmed"),
                                 ({"source_ref": ""}, "fact_source")):
            with self.subTest(change=change):
                profile, listing, _ = jp_compatibility_fixture()
                profile["facts"][1].update(change)
                issues = quality.check_local(profile, listing)
                self.assertIn(expected, {i["code"] for i in issues})

    def test_model_fact_requires_individual_full_identifiers(self):
        profile, listing, _ = jp_compatibility_fixture()
        profile["facts"][1]["value"] = ["HD-500A～HD-500F"]
        self.assertIn("compatible_models_shape", {i["code"] for i in quality.check_local(profile, listing)})


    def test_field_layout_feedback_is_advisory_and_keeps_metrics_unknown(self):
        self.import_and_classify()
        self.listing["title"] = "テスト ペン立て " + "文" * 35
        self.listing["item_highlight"] = "文具収納用"
        self.listing["bullets"][0] = "【ペン立て】ステンレス製。高さ15 cm。"
        write(self.run, "listing.json", self.listing)
        before = json.loads((self.run / "05_title_keywords.json").read_text())["field_strategy"]
        result = keywords.coverage(self.run, write_placement=True)
        layout = result["targets"]["single"]["field_layout"]
        self.assertEqual((layout["title_chars"], layout["item_highlight_chars"]), (len(self.listing["title"]), 5))
        self.assertEqual(layout["title_opening_target_chars"], [35, 40])
        self.assertEqual(layout["title_opening"], self.listing["title"][:40])
        self.assertEqual(layout["bullet_openings"][0]["chars"], len(self.listing["bullets"][0]))
        self.assertEqual(len(layout["bullet_openings"]), 5)
        self.assertIn("ペン立て", layout["bullet_openings"][0]["exact_keyword_hits"])
        metrics = {r["keyword"]: r for r in layout["top_keywords"]}
        self.assertEqual(metrics["ペン立て"]["searches"], 0)
        self.assertIsNone(metrics["文具収納"]["searches"])
        self.assertIsNone(metrics["文具収納"]["title_position"])
        self.assertEqual(json.loads((self.run / "05_title_keywords.json").read_text())["field_strategy"], before)

    def test_strategy_requires_all_five_openings_and_every_supplied_target(self):
        self.import_and_classify()
        decisions = json.loads((self.run / "03_keyword_decisions.json").read_text())
        plan = json.loads((self.run / "05_title_keywords.json").read_text())
        self.assertFalse(keywords.check_usage(self.profile, decisions, plan))
        plan["field_strategy"][0]["bullet_openings"].pop()
        self.assertIn("field_strategy_openings", {i["code"] for i in keywords.check_usage(self.profile, decisions, plan)})
        plan["field_strategy"] = []
        self.assertIn("field_strategy_targets", {i["code"] for i in keywords.check_usage(self.profile, decisions, plan)})

    def test_keyword_changes_reset_field_layout_review_but_keep_factual_review(self):
        self.import_and_classify()
        profile_path, listing_path = self.run / "01_product_profile.json", self.run / "listing.json"
        previous = quality.make_review_template(profile_path, listing_path)
        for record in previous["records"]:
            record.update(status="pass", evidence="synthetic-test:review")
        plan = json.loads((self.run / "05_title_keywords.json").read_text())
        plan["field_strategy"][0]["title"] += "补充选词依据。"
        write(self.run, "05_title_keywords.json", plan)
        current = quality.make_review_template(profile_path, listing_path, previous=previous)
        checks = {r["check"]: r for r in current["records"] if r["target"] == "single"}
        self.assertEqual(checks["field_layout"]["status"], "pending")
        self.assertEqual(checks["keyword_usage"]["status"], "pending")
        self.assertEqual(checks["factual_support"]["status"], "pass")
        self.assertTrue(checks["field_layout"]["guidance"])

    def test_rule_changes_reset_content_review_and_invalidate_cached_report(self):
        self.import_and_classify()
        (self.run / "06_qa.json").unlink()
        pp, lp = self.run / "01_product_profile.json", self.run / "listing.json"
        review = quality.make_review_template(pp, lp)
        for record in review["records"]:
            record.update(status="pass", evidence="synthetic:reviewed content")
        unchanged = quality.make_review_template(pp, lp, previous=review)
        self.assertEqual(unchanged["carried_over"], len(review["records"]))
        policy = json.loads(quality.POLICY_PATH.read_text())
        policy["checked_at"] = "2099-01-01"
        policy["version"] = "metadata-only"
        new_policy = write(self.root, "policy.json", policy)
        with patch.object(quality, "POLICY_PATH", new_policy):
            self.assertEqual(quality.make_review_template(pp, lp, previous=review)["carried_over"], len(review["records"]))
        with patch.object(quality.backend_cli, "run_cli", return_value={"exit_code": 0, "response": {"ok": True, "errors": []}}):
            backend_result = quality.run_backend(self.profile, self.listing)
        kwargs = dict(review=review, backend=backend_result, fingerprints=quality.file_fingerprints(pp, lp), keywords=keywords.check_run(self.run))
        validation = quality.validate_bundle(self.profile, self.listing, **kwargs)
        self.assertEqual(validation["status"], "passed", validation["issues"])
        write(self.run, "08_semantic_review.json", review)
        write(self.run, "08_backend_validation.json", backend_result)
        write(self.run, "08_validation.json", validation)
        self.assertEqual(renderer.build_report(self.run)[2], "passed")
        policy["semantic_guidance"]["field_layout"] += " 合成测试的新布局要求"
        write(self.root, "policy.json", policy)
        with patch.object(quality, "POLICY_PATH", new_policy):
            changed = quality.make_review_template(pp, lp, previous=review)
            self.assertEqual(changed["carried_over"], 0)
            self.assertTrue(all(r["status"] == "pending" for r in changed["records"]))
            stale = quality.validate_bundle(self.profile, self.listing, **kwargs)
            self.assertIn("review_rules_stale", {i["code"] for i in stale["issues"]})
        with patch.object(renderer, "POLICY_PATH", new_policy):
            self.assertEqual(renderer.build_report(self.run)[2], "incomplete")

    def test_actual_cli_coverage_review_and_html_cannot_claim_missing_backend_passed(self):
        self.import_and_classify()
        result = self.invoke("keyword_quality.py", "coverage", "--run-dir", self.run, "--write-placement")
        self.assertEqual(result.returncode, 0, result.stderr)
        common = ["--profile", self.run / "01_product_profile.json", "--listing", self.run / "listing.json", "--qa", self.run / "06_qa.json"]
        result = self.invoke("listing_quality.py", "review-template", *common, "--output", self.run / "08_semantic_review.json")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.invoke("listing_quality.py", "check", *common, "--review", self.run / "08_semantic_review.json", "--output", self.run / "08_validation.json")
        self.assertEqual(result.returncode, 1, result.stderr)
        validation = json.loads((self.run / "08_validation.json").read_text())
        self.assertEqual(validation["local"]["status"], "passed", validation["issues"])
        self.assertEqual(validation["status"], "incomplete")
        result = self.invoke("render_listing.py", "--run-dir", self.run)
        self.assertEqual(result.returncode, 0, result.stderr)
        rendered = json.loads(result.stdout)
        self.assertEqual(rendered["validation_status"], "incomplete")
        self.assertEqual(rendered["files"], ["listing.md", "listing.json", "report.html"])
        self.assertTrue(all((self.run / name).is_file() for name in rendered["files"]))
        self.assertFalse((self.run / "07_listing.md").exists())
        self.assertFalse((self.run / "07_listing.json").exists())
        markdown = (self.run / "listing.md").read_text()
        page = (self.run / "report.html").read_text()
        self.assertIn("ペン立て", markdown)
        self.assertNotIn("犬用 ドア", markdown)
        self.assertIn("尚未完成验收", page)
        self.assertNotRegex(page, r"__DATA_[A-Z_]+__")
        self.assertEqual(page.count('class="chapter"'), 7)
        self.assertIn('class="listing-title-pair"', page)
        self.assertIn('class="product-highlight"', page)


    def test_missing_backend_credentials_prevent_download_and_requests(self):
        with patch.object(backend, "select_cli", side_effect=AssertionError("must not download without credentials")):
            result = backend.run_cli("validate", site="JP", listing_file=write(self.run, "input.json", {}),
                                     config=self.root / "absent.json")
        self.assertEqual(result["error_code"], "config_unreadable")

    def test_backend_rejects_unused_qa_and_other_sites_before_setup(self):
        with patch.object(backend, "select_cli", side_effect=AssertionError("unsupported requests must not prepare CLI")), \
             patch.object(backend, "load_config", side_effect=AssertionError("unsupported requests must not load credentials")):
            for command, site in (("qa", "JP"), ("qa", "US"), ("validate", "US")):
                result = backend.run_cli(command, site=site)
                self.assertEqual(result["error_code"], "invalid_arguments")
                self.assertIsNone(result["exit_code"])

    def test_source_units_remain_unchanged_for_japanese_consumables(self):
        profile = copy.deepcopy(self.profile)
        profile["measurements"] = [
            {"measurement_id": "length", "kind": "length", "value": "230.00", "unit": "mm"},
            {"measurement_id": "weight", "kind": "weight", "value": "120", "unit": "g"},
            {"measurement_id": "volume", "kind": "volume", "value": "250", "unit": "ml"}]
        normalized = quality.normalize_profile(profile)
        self.assertEqual([m["display_text"] for m in normalized["measurements"]], ["230 mm", "120 g", "250 ml"])
        self.assertEqual([m["value"] for m in normalized["measurements"]], ["230.00", "120", "250"])

    def test_jp_acceptance_and_report_use_product_questions_without_qa_collection(self):
        self.import_and_classify()
        (self.run / "06_qa.json").unlink()
        self.listing["buyer_question_coverage"] = [{
            "question": "素材は？ <script>bad()</script>", "status": "covered",
            "location": "第一条五点", "source": "local_editorial"}]
        write(self.run, "listing.json", self.listing)
        keywords.coverage(self.run, write_placement=True)
        keyword_status = keywords.check_run(self.run)
        self.assertEqual(keyword_status["status"], "passed", keyword_status)
        review = quality.make_review_template(self.run / "01_product_profile.json", self.run / "listing.json")
        for record in review["records"]:
            record.update(status="pass", evidence="synthetic-test: content reviewed against supplied fixture")
        with patch.object(quality.backend_cli, "run_cli", return_value={"exit_code": 0, "response": {"ok": True, "errors": []}}):
            backend_result = quality.run_backend(self.profile, self.listing)
        result = quality.validate_bundle(self.profile, self.listing, review=review, backend=backend_result,
                                        fingerprints=quality.file_fingerprints(self.run / "01_product_profile.json", self.run / "listing.json"),
                                        keywords=keyword_status)
        self.assertEqual(result["status"], "passed", result["issues"])
        write(self.run, "08_semantic_review.json", review)
        write(self.run, "08_backend_validation.json", backend_result)
        write(self.run, "08_validation.json", result)
        _, page, status = renderer.build_report(self.run)
        self.assertEqual(status, "passed")
        self.assertIn("第一条五点", page)
        self.assertIn("&lt;script&gt;bad()&lt;/script&gt;", page)
        self.assertNotIn("<script>bad()</script>", page)
        self.assertNotIn("当前连接器仅接 US", page)


    def test_shared_configuration_rotation_preserves_aba_fields_and_redacts_status(self):
        from listing_config import configure, config_status
        state = self.root / "shared"
        configure(state, {"aba_mcp": {"access_token": "synthetic-aba-secret"}})
        configure(state, {"backend_token": "synthetic-backend-secret"})
        data = json.loads((state / "config.json").read_text())
        self.assertEqual(data["aba_mcp"]["access_token"], "synthetic-aba-secret")
        status = json.dumps(config_status(state))
        self.assertNotIn("synthetic-aba-secret", status)
        self.assertNotIn("synthetic-backend-secret", status)

    def test_validation_binary_integrity_and_verified_cache_reuse(self):
        fixture = b"synthetic-cli"
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps({"revision": "test-revision", "skill_path": "skills/lc_amazon_listing",
                                        "sha256": {"laochen-cli-v2-linux-amd64": sha256(fixture).hexdigest()}}))
        with patch.object(environment, "MANIFEST", manifest), patch.object(environment, "STATE", self.root), \
             patch.object(environment.platform, "system", return_value="Linux"), \
             patch.object(environment.platform, "machine", return_value="x86_64"):
            with patch.object(environment, "urlopen", return_value=io.BytesIO(b"tampered")):
                with self.assertRaises(environment.SetupError):
                    environment.prepare_backend_cli()
            with patch.object(environment, "urlopen", return_value=io.BytesIO(fixture)):
                path = environment.prepare_backend_cli()
            self.assertEqual(path.read_bytes(), fixture)
            with patch.object(environment, "urlopen", side_effect=AssertionError("verified cache must be reused")):
                self.assertEqual(environment.prepare_backend_cli(), path)


if __name__ == "__main__":
    unittest.main()

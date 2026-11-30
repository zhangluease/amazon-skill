import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'skills/amazon-jp-competitor-tracking/scripts'
sys.path.insert(0, str(SCRIPTS))
try:
    from feishu_plan import create_plan
    from feishu_cli import build_patch, apply_one, cli_environment, REQUIRED_SCOPES
    from feishu_competitor_rules import PRICE_FLAG, compare_group_prices, originality_references
    from competitor_core import ApiError, CHANGE_SCHEMA, declared_package_quantity, title_original_claim
    from competitor_changes import normalize_changes
    from competitor_core import window
finally:
    sys.path.pop(0)

URL = 'https://tenant.feishu.cn/wiki/Node123?table=tblDemo&view=vewDemo'
ASIN = 'B07RPLXMXD'
SCHEMA = [
    {'id': 'fldTitle', 'name': '标题', 'type': 'text'},
    {'id': 'fldBrand', 'name': '品牌', 'type': 'text'},
    {'id': 'fldOriginal', 'name': '是否原装', 'type': 'select', 'options': [{'name': '是'}, {'name': '否'}]},
    {'id': 'fldSales', 'name': '子体销量', 'type': 'text'},
    {'id': 'fldMedia', 'name': '图片变化', 'type': 'select', 'options': [{'name': '是'}, {'name': '否'}]},
    {'id': 'fldStock', 'name': '库存状态（是/否）断货', 'type': 'select', 'options': [{'name': '是'}, {'name': '否'}]},
    {'id': 'fldPrice', 'name': '当前售价', 'type': 'text'},
    {'id': 'fldFluctuation', 'name': '价格波动（超10%）', 'type': 'select', 'options': [{'name': '是'}, {'name': '否'}]},
    {'id': 'fldQuantity', 'name': '数量装', 'type': 'number'},
    {'id': 'fldAsin', 'name': 'ASIN', 'type': 'text'},
    {'id': 'fldGroup', 'name': '分组', 'type': 'text'},
    {'id': 'fldTime', 'name': '抓取时间', 'type': 'updated_at'},
]


def product(marker=False):
    return {'asin': ASIN, 'title': '互換フィルター 2個入り', 'brand': 'Fixture', 'price': 1852,
            'delivery_destination': {'country_code': 'JP', 'verified': True},
            'field_sources': {'price': 'amazon_jp_verified_delivery.price'},
            'media_change_observed': marker, 'history': {'schema': CHANGE_SCHEMA, 'status': 'ok'},
            'stock': 'in_stock', 'package_quantity': 2}


class FakeClient:
    def __init__(self, output, rows):
        self.output, self.rows, self.writes = Path(output), copy.deepcopy(rows), []

    def records(self, target, schema, record_ids):
        return [copy.deepcopy(row) for row in self.rows if row['record_id'] in record_ids]

    def update(self, target, updates):
        self.writes.append(copy.deepcopy(updates))
        names = {field['id']: field['name'] for field in SCHEMA}
        for row in self.rows:
            for key, value in updates.get(row['record_id'], {}).items():
                row[names[key]] = value


class FeishuTests(unittest.TestCase):
    def test_environment_checks_only_local_user_scopes_and_omits_identity(self):
        missing_scope = 'base:record:update'
        status = {'appId': 'private-app-id', 'identities': {'user': {'available': True, 'userName': 'Private Name',
                  'openId': 'private-user-id', 'scope': ' '.join(REQUIRED_SCOPES - {missing_scope})}}}
        answers = [subprocess.CompletedProcess([], 0, 'lark-cli version 1.0.100', ''),
                   subprocess.CompletedProcess([], 0, json.dumps(status), '')]
        with patch('feishu_cli.find_cli', return_value='/fixture/lark-cli'), patch('feishu_cli.subprocess.run', side_effect=answers) as run:
            report = cli_environment()
        self.assertTrue(report['runnable'])
        self.assertFalse(report['ready'])
        self.assertEqual(report['missing_scopes'], [missing_scope])
        self.assertEqual(run.call_args.args[0], ['/fixture/lark-cli', 'auth', 'status', '--json'])
        self.assertNotIn('private', json.dumps(report).lower())

    def test_plan_uses_empty_title_and_preserves_distinct_record_ids(self):
        rows = [{'record_id': 'recOld', 'ASIN': ASIN, '标题': '旧标题'},
                {'record_id': 'recNew', 'ASIN': ASIN, '标题': ' \n'},
                {'record_id': 'recSecond', 'ASIN': 'B07WQGD7G1', '标题': None}]
        plan = create_plan(rows, URL, columns=['ASIN', '标题'])
        self.assertEqual([row['record_id'] for row in plan['new_rows']], ['recNew', 'recSecond'])
        self.assertEqual([row['record_id'] for row in plan['update_rows']], ['recOld'])
        self.assertEqual(plan['update_fetch_asins'], [])
        self.assertEqual(plan['phase_order'], ['new_rows', 'update_rows'])
        self.assertEqual(plan['write_operation'], 'update_existing_records_only')

    def test_missing_title_column_cannot_turn_entire_table_into_new_records(self):
        with self.assertRaisesRegex(ApiError, 'FEISHU_REQUIRED_COLUMNS'):
            create_plan([{'record_id': 'recNew', 'ASIN': ASIN}], URL, columns=['ASIN'])

    def test_conflicting_asin_and_link_are_skipped_and_duplicate_record_ids_stop(self):
        row = {'record_id': 'recNew', 'ASIN': ASIN, '链接': 'https://www.amazon.co.jp/dp/B07WQGD7G1'}
        plan = create_plan([row], URL, columns=['ASIN', '标题', '链接'])
        self.assertEqual(plan['new_rows'], [])
        self.assertEqual(plan['invalid_rows'][0]['code'], 'FEISHU_ASIN_LINK_MISMATCH')
        with self.assertRaisesRegex(ApiError, 'DUPLICATE_FEISHU_RECORD_ID'):
            create_plan([row, row], URL, columns=['ASIN', '标题'])

    def test_media_yes_no_unknown_and_outdated_schema_are_distinct(self):
        before = {'ASIN': ASIN, '标题': None}
        self.assertEqual(build_patch(product(True), before, SCHEMA)['fields']['图片变化'], ['是'])
        self.assertEqual(build_patch(product(False), before, SCHEMA)['fields']['图片变化'], ['否'])
        self.assertNotIn('图片变化', build_patch(product(None), before, SCHEMA)['fields'])
        old = product(False)
        old['history']['schema'] = 'obsolete-schema'
        self.assertNotIn('图片变化', build_patch(old, before, SCHEMA)['fields'])
        old = product(False)
        old['history']['status'] = 'unavailable'
        self.assertNotIn('图片变化', build_patch(old, before, SCHEMA)['fields'])

    def test_stock_false_is_in_stock_and_readonly_manual_fields_are_not_written(self):
        patch = build_patch(product(False), {'ASIN': ASIN}, SCHEMA)['fields']
        self.assertEqual(patch['库存状态（是/否）断货'], ['否'])
        self.assertEqual(patch['数量装'], 2)
        for name in ('抓取时间', '分组', 'ASIN'):
            self.assertNotIn(name, patch)

    def test_raw_login_mask_stops_writeback_instead_of_replacing_real_cells(self):
        for field in ('title', 'brand', 'price', 'child_monthly_purchased'):
            data = product()
            data[field] = '****'
            with self.subTest(field=field), self.assertRaisesRegex(ApiError, 'FEISHU_SOURCE_REQUIRES_LOGIN'):
                build_patch(data, {'ASIN': ASIN, '当前售价': '￥2,204'}, SCHEMA)

    def test_originality_uses_title_then_existing_marking_and_same_group_brand(self):
        before = {'ASIN': ASIN, '分组': 'G', '是否原装': []}
        data = dict(product(), brand='LEVOIT', title='交換用フィルター')
        reference = {'分组': 'G', '品牌': 'Levoit', '是否原装': ['是']}
        refs = originality_references([reference])
        self.assertEqual(build_patch(data, before, SCHEMA, original_references=refs)['fields']['是否原装'], ['是'])
        self.assertEqual(build_patch(data, dict(before, 是否原装=['否']), SCHEMA,
                                     original_references=refs)['fields']['是否原装'], ['否'])
        self.assertEqual(build_patch(dict(data, title_original_claim=False), before, SCHEMA,
                                     original_references=refs)['fields']['是否原装'], ['否'])
        self.assertEqual(build_patch(dict(data, brand='ＢＢＴ＼ＢＡＭＢＯＯＳＴ'), before, SCHEMA)['fields']['是否原装'], ['否'])
        conflicted = originality_references([reference, dict(reference, 是否原装=['否'])])
        self.assertNotIn('是否原装', build_patch(data, before, SCHEMA, original_references=conflicted)['fields'])
        self.assertFalse(title_original_claim('純正品同等 フィルター'))
        self.assertTrue(title_original_claim('パナソニック 純正品 フィルター'))

    def test_group_price_compares_competitors_at_strict_ten_percent_boundary(self):
        def row(number, brand, sales, price, original='否', group='G'):
            return {'record_id': f'rec{number}', 'ASIN': f'B000000{number:03}', '分组': group, '品牌': brand,
                    '是否原装': [original], '子体销量': sales, '当前售价': price}

        first, second = row(1, 'Other1', '200+', '￥1,100'), row(2, 'Other2', '100+', 'JPY 1,000')
        rows = [first, second, row(3, 'OEM', '1,000+', '1円', '是'), row(4, 'ＢＢＴ＼ＢＡＭＢＯＯＳＴ', '2,000+', '¥1'),
                row(5, 'HOUQUA', 'N/A', ''), row(6, 'Bamboost', 'N/A', '', group='Other')]
        decision, = compare_group_prices(rows, {'G'})
        self.assertEqual(decision['value'], ['否'])
        self.assertEqual(decision['target_record_ids'], ['rec4', 'rec5'])
        self.assertEqual([item['asin'] for item in decision['competitors']], [first['ASIN'], second['ASIN']])
        same_asin = dict(first, record_id='recDuplicate')
        self.assertEqual(compare_group_prices([first, same_asin, rows[3]], {'G'})[0]['reason'],
                         'insufficient_competitors')
        first['当前售价'] = '￥899'
        self.assertEqual(compare_group_prices(rows, {'G'})[0]['value'], ['是'])
        third = row(7, 'Other3', '１００＋', '￥900')
        self.assertEqual(compare_group_prices(rows + [third], {'G'})[0]['reason'], 'tied_top_sales')
        third['子体销量'] = 'N/A'
        self.assertEqual(compare_group_prices(rows + [third], {'G'})[0]['reason'], 'unknown_or_conflicting_child_sales')
        second['当前售价'] = '￥0'
        self.assertEqual(compare_group_prices(rows, {'G'})[0]['reason'], 'invalid_or_conflicting_current_price')
        self.assertNotIn(PRICE_FLAG, build_patch(product(), {'ASIN': ASIN, '当前售价': '￥1'}, SCHEMA)['fields'])

    def test_snapshot_price_or_unconfirmed_delivery_preserves_existing_current_price(self):
        before = {'ASIN': ASIN, '当前售价': '￥100', '价格波动（超10%）': ['是']}
        for data in (
            dict(product(), field_sources={'price': 'product.price'}),
            dict(product(), delivery_destination={'country_code': 'JP', 'verified': False}),
        ):
            fields = build_patch(data, before, SCHEMA)['fields']
            self.assertNotIn('当前售价', fields)
            self.assertNotIn('价格波动（超10%）', fields)
            self.assertEqual(fields['品牌'], 'Fixture')

    def test_record_id_write_and_readback_do_not_modify_other_rows_with_same_asin(self):
        before = {'record_id': 'recNew', 'ASIN': ASIN, '标题': None, '分组': 'keep'}
        another = {'record_id': 'recOther', 'ASIN': ASIN, '标题': '不可改'}
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient(tmp, [before, another])
            result = apply_one(client, {}, SCHEMA, before, product())
            self.assertEqual(result['status'], 'verified')
            self.assertEqual(set(client.writes[0]), {'recNew'})
            self.assertEqual(client.rows[1], another)
            self.assertEqual(client.rows[0]['分组'], 'keep')

    def test_lost_owner_stops_before_remote_update(self):
        before = {'record_id': 'recNew', 'ASIN': ASIN, '标题': None}
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient(tmp, [before])
            calls = []
            def check_owner():
                calls.append(1)
                if len(calls) == 2:
                    raise ApiError('CLAIM_LOST')
            with self.assertRaisesRegex(ApiError, 'CLAIM_LOST'):
                apply_one(client, {}, SCHEMA, before, product(), ownership_check=check_owner)
            self.assertEqual(client.writes, [])

    def test_concurrent_edit_stops_before_any_remote_write(self):
        before = {'record_id': 'recNew', 'ASIN': ASIN, '标题': None}
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient(tmp, [dict(before, 标题='用户刚修改')])
            with self.assertRaisesRegex(ApiError, 'FEISHU_RECORD_CHANGED_SINCE_READ'):
                apply_one(client, {}, SCHEMA, before, product())
            self.assertEqual(client.writes, [])

    def test_gallery_marker_ignores_other_types_and_outside_week_but_keeps_positive(self):
        scope = window('2026-11-24')
        rows = [{'changeType': n, 'timePoint': '2026-11-20 00:00:00', 'ignored_details': 'discard'}
                for n in range(8)]
        rows.append({'changeType': 2, 'timePoint': '2026-11-17 23:59:59'})
        result = normalize_changes(rows, scope)
        self.assertTrue(result['media_change_observed'])
        self.assertEqual([row['changeType'] for row in result['events']], [2, 4, 6, 7])
        self.assertTrue(all('ignored_details' not in row for row in result['events']))
        self.assertFalse(normalize_changes([{'changeType': 1, 'timePoint': '2026-11-20'}], scope)['media_change_observed'])
        self.assertIsNone(normalize_changes([{'changeType': 8, 'timePoint': '2026-11-20'}], scope)['media_change_observed'])

    def test_package_quantity_does_not_guess_mixed_components_or_model_numbers(self):
        self.assertEqual(declared_package_quantity('V10 2個入り'), 2)
        self.assertEqual(declared_package_quantity('Core 300 互換品 2セット入り'), 2)
        self.assertEqual(declared_package_quantity('Core 300 兼容品 2套'), 2)
        self.assertEqual(declared_package_quantity('Core 300 2件装'), 2)
        self.assertEqual(declared_package_quantity('Core Mini 互換フィルター、２パック'), 2)
        self.assertEqual(declared_package_quantity('Filter 3-Pack'), 3)
        self.assertEqual(declared_package_quantity('Filter Pack of 2'), 2)
        self.assertIsNone(declared_package_quantity('V10 SV12 969082-02'))
        self.assertIsNone(declared_package_quantity('PC150本体に対応、フィルター1枚あたり'))
        self.assertIsNone(declared_package_quantity('フィルター2個とブラシ1本'))


if __name__ == '__main__':
    unittest.main()

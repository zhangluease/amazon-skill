"""Rules for Feishu originality and same-group competitor price comparison."""
from collections import defaultdict
from decimal import Decimal
import re
import unicodedata

from competitor_core import ASIN_RE
from feishu_plan import cell_text

PRICE_FLAG = '价格波动（超10%）'
PRICE_COLUMNS = {'ASIN', '分组', '品牌', '是否原装', '子体销量', '当前售价', PRICE_FLAG}
HOUSE_BRANDS = {'bamboost', 'bbt', 'bbt/bamboost', 'houqua'}


def brand_key(brand):
    return unicodedata.normalize('NFKC', cell_text(brand)).casefold().replace('\\', '/')


def original_value(row):
    return {'是': True, '否': False}.get(cell_text(row.get('是否原装')))


def originality_references(rows):
    """Use consistent, existing markings within the same group and brand."""
    choices = defaultdict(lambda: defaultdict(set))
    for row in rows:
        group, brand, original = cell_text(row.get('分组')), brand_key(row.get('品牌')), original_value(row)
        if group and brand and original is not None:
            choices[group][brand].add(original)
    return {group: {name: next(iter(values)) if len(values) == 1 else None for name, values in brands.items()}
            for group, brands in choices.items()}


def listing_originality(product, before, references):
    title_claim = product.get('title_original_claim')
    if type(title_claim) is bool:
        return title_claim
    existing = original_value(before)
    if existing is not None:
        return existing
    brand = brand_key(product.get('brand') or before.get('品牌'))
    known = references.get(cell_text(before.get('分组')), {})
    if brand in known:
        return known[brand]
    return False if brand in HOUSE_BRANDS else None


def sales_rank(value):
    """Order by the displayed sales tier, preserving N/A as unknown."""
    text = unicodedata.normalize('NFKC', cell_text(value))
    match = re.fullmatch(r'(\d+(?:,\d{3})*)\s*\+?', text)
    return int(match[1].replace(',', '')) if match else None


def current_price(value):
    text = unicodedata.normalize('NFKC', cell_text(value))
    match = re.fullmatch(r'(?:(?:JP)?¥\s*|JPY\s+)?(\d+(?:,\d{3})*(?:\.\d+)?)\s*(?:円)?', text, re.I)
    if match:
        price = Decimal(match[1].replace(',', ''))
        return price if price > 0 else None


def compare_group_prices(rows, groups):
    by_group = defaultdict(list)
    for row in rows:
        group = cell_text(row.get('分组'))
        if group in groups:
            by_group[group].append(row)
    results = []
    for group, group_rows in sorted(by_group.items()):
        recipients = [row['record_id'] for row in group_rows if brand_key(row.get('品牌')) in HOUSE_BRANDS]
        if not recipients:
            continue
        result = {'group': group, 'target_record_ids': recipients}
        results.append(result)
        competitors = defaultdict(list)
        for row in group_rows:
            if original_value(row) is False and brand_key(row.get('品牌')) not in HOUSE_BRANDS:
                asin = cell_text(row.get('ASIN')).upper()
                if ASIN_RE.fullmatch(asin):
                    competitors[asin].append(row)
        if len(competitors) < 2:
            result['reason'] = 'insufficient_competitors'
            continue
        ranks = {asin: {sales_rank(row.get('子体销量')) for row in listings} - {None}
                 for asin, listings in competitors.items()}
        if any(len(values) != 1 for values in ranks.values()):
            result['reason'] = 'unknown_or_conflicting_child_sales'
            continue
        ordered = sorted(((next(iter(values)), asin) for asin, values in ranks.items()), reverse=True)
        if ordered[0][0] == ordered[1][0] or len(ordered) > 2 and ordered[1][0] == ordered[2][0]:
            result['reason'] = 'tied_top_sales'
            continue
        top_two = ordered[:2]
        prices = [{current_price(row.get('当前售价')) for row in competitors[asin]} - {None}
                  for _, asin in top_two]
        if any(len(values) != 1 for values in prices):
            result['reason'] = 'invalid_or_conflicting_current_price'
            continue
        first, second = (next(iter(values)) for values in prices)
        difference = abs(first - second)
        result.update(value=['是' if difference * 10 > second else '否'],
                      difference_percent=str(difference / second * 100),
                      competitors=[{'asin': asin, 'sales_tier': tier, 'price_jpy': str(price)}
                                   for (tier, asin), price in zip(top_two, (first, second))])
    return results

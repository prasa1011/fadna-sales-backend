import unittest
from product_mapping_engine import Rule, resolve_product, phrase_in_name, legacy_rules_to_draft


def rule(id, product, groups, excluded=(), **kw):
    return Rule(id=id, product_key=product, rule_type='TAGS',
                tag_groups=tuple(tuple(g) for g in groups),
                excluded_tags=tuple(excluded), **kw)

class MappingTests(unittest.TestCase):
    def setUp(self):
        self.rules = [
            rule('satiny', 'SATINY', [('SATINY',)], ['ACQUA','AQUA','SHAMPOO']),
            rule('acqua', 'SATINY_ACQUA', [('SATINY',), ('ACQUA', 'AQUA')], ['SHAMPOO']),
            rule('shampoo', 'SATINY SHAMPOO', [('SATINY',), ('SHAMPOO',)]),
        ]
    def test_standard(self):
        self.assertEqual(resolve_product('ERP_API_1', None, 'Fadna Satiny 30ml', self.rules).product_key, 'SATINY')
    def test_acqua_alias(self):
        self.assertEqual(resolve_product('ERP_API_1', None, 'SATINY AQUA WATER BASE', self.rules).product_key,'SATINY_ACQUA')
    def test_shampoo(self):
        self.assertEqual(resolve_product('ERP_API_1', None, 'SATINY SHAMPOO', self.rules).product_key, 'SATINY SHAMPOO')
    def test_unknown_is_unmapped(self):
        self.assertEqual(resolve_product('ERP_API_1', None, 'NEW HERBAL PRODUCT', self.rules).status, 'UNMAPPED')
    def test_ambiguity(self):
        x = [rule('a','A',[('SATINY',)]), rule('b','B',[('SATINY',)])]
        self.assertEqual(resolve_product('ERP_API_1','P123','SATINY 30ML',x).status,'REVIEW_REQUIRED')
    def test_code_name_conflict_requires_review(self):
        x = self.rules + [Rule(id='code1', product_key='ORTHO', rule_type='CODE', product_code='P123')]
        self.assertEqual(resolve_product('ERP_API_1','P123','SATINY 30ML',x).status,'REVIEW_REQUIRED')
    def test_word_boundary(self):
        self.assertFalse(phrase_in_name('STEAM', 'TEA'))
        self.assertTrue(phrase_in_name('FADNA TEA PACK', 'TEA'))
    def test_inactive(self):
        x=[rule('one','SATINY',[('SATINY',)],active=False)]
        self.assertEqual(resolve_product('ERP_API_1','','SATINY',x).status,'UNMAPPED')
    def test_source_scoped(self):
        x=[Rule(id='one',product_key='SATINY',rule_type='CODE',product_code='A1',source_system='ERP_API_2')]
        self.assertEqual(resolve_product('ERP_API_1','A1','',x).status,'UNMAPPED')
    def test_legacy_drafts_inactive(self):
        self.assertFalse(legacy_rules_to_draft({'rules':[{'target_category':'TEA','keywords':['TEA']}]})[0]['is_active'])

if __name__ == '__main__':
    unittest.main()

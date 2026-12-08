import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from build_tag_question_viewer import compact_card, embedded_json


class QuestionViewerTests(unittest.TestCase):
    def test_embedded_json_roundtrips_script_terminators_and_unicode(self):
        data={'name':'</script><script>alert(1)</script>', 'text':'Less < more; λ; \\u003c'}
        encoded=embedded_json(data)
        self.assertNotIn('<',encoded)
        self.assertEqual(json.loads(encoded),data)

    def test_both_faces_keep_their_own_images_and_rules(self):
        card={'name':'A // B','oracle_id':'123','card_faces':[
            {'name':'A','oracle_text':'Front rule','image_uris':{'normal':'https://example.com/a.png'}},
            {'name':'B','oracle_text':'Back rule','image_uris':{'normal':'https://example.com/b.png'}}]}
        actual=compact_card(card)
        self.assertEqual([f['text'] for f in actual['faces']],['Front rule','Back rule'])
        self.assertEqual([f['image'] for f in actual['faces']],['https://example.com/a.png','https://example.com/b.png'])

    def test_split_faces_can_share_the_printed_card_image(self):
        card={'name':'A // B','oracle_id':'123','image_uris':{'normal':'https://example.com/shared.png'},
              'card_faces':[{'name':'A'},{'name':'B'}]}
        self.assertEqual([f['image'] for f in compact_card(card)['faces']],['https://example.com/shared.png']*2)


if __name__=='__main__':unittest.main()

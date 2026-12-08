import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from question_review import rejected_tags,validate_question_tags


class QuestionReviewTests(unittest.TestCase):
    def test_aliases_are_excluded_without_excluding_remaining_drafts(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'review.json'
            path.write_text(json.dumps({'rejected':[{'tag':'umbrella'}],'excluded_aliases':['same-umbrella'],
                                        'remaining_drafts':['mechanical']}))
            self.assertEqual(rejected_tags(path),{'umbrella','same-umbrella'})
            with self.assertRaises(ValueError):validate_question_tags({'same-umbrella'},review_path=path)
            self.assertEqual(validate_question_tags({'mechanical'},review_path=path),set())
            self.assertEqual(validate_question_tags({'umbrella'},allow_rejected=True,review_path=path),{'umbrella'})


if __name__=='__main__':unittest.main()

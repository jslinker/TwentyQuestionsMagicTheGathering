import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from generate_tree import load_semantic_questions
from improve_v2 import histogram
from promote_tag_candidate import prepare_candidate, semantic_summary


class CandidatePromotionTests(unittest.TestCase):
    def test_presentation_changes_preserve_every_partition_and_duplicate_record(self):
        raw={'question':'[Oracle tag] cast-trigger',
             'yes':{'card_name':'Alpha','record_count':2},'no':{'card_name':'Beta'}}
        before=copy.deepcopy(raw)
        entries=[{'tag':'cast-trigger','question':'Does casting trigger an ability?',
                  'explanation':'Include abilities triggered by casting this spell itself.'}]
        tree,tags=prepare_candidate(raw,entries,{'cast-trigger'})
        self.assertEqual(tags,{'cast-trigger'})
        self.assertEqual(tree['question'],entries[0]['question'])
        self.assertEqual(tree['explanation'],entries[0]['explanation'])
        self.assertEqual(tree['oracle_tag'],'cast-trigger')
        self.assertEqual(histogram(tree),histogram(raw))
        self.assertEqual(tree['yes']['record_count'],2)
        self.assertEqual(raw,before)

    def test_unknown_or_unapproved_additions_are_rejected(self):
        raw={'question':'[Oracle tag] extra','yes':{'card_name':'A'},'no':{'card_name':'B'}}
        with self.assertRaisesRegex(ValueError,'unapproved'):
            prepare_candidate(raw,[{'tag':'extra','question':'Extra?'}],set())

    def test_config_cannot_reintroduce_an_excluded_umbrella(self):
        with tempfile.TemporaryDirectory() as d:
            snapshot=Path(d)/'tags.json';config=Path(d)/'questions.json'
            snapshot.write_text(json.dumps({'data':[{'label':'hate','oracle_ids':['A']}]}))
            config.write_text(json.dumps({'questions':[{'tag':'hate','question':'Disruption?'}]}))
            with self.assertRaisesRegex(ValueError,'excluded'):
                load_semantic_questions(snapshot,config)

    def test_name_phase_metadata_is_retained_and_counted_by_records(self):
        raw={'question':'[Oracle tag] cast-trigger','yes':{'card_name':'A'},
             'no':{'question':'Name?', 'phase':'name','name_test':{'kind':'word_count','value':1},
                   'fallback_group_size':2,'yes':{'card_name':'B','record_count':2},'no':{'card_name':'C'}}}
        tree,_=prepare_candidate(raw,[{'tag':'cast-trigger','question':'Cast?','explanation':'Help'}],{'cast-trigger'})
        phase,fallback,used=semantic_summary(tree)
        self.assertEqual(phase['represented_records'],4)
        self.assertEqual(fallback['records_entering_name_phase'],3)
        self.assertEqual(fallback['distinct_names_entering_name_phase'],2)
        self.assertEqual(fallback['name_question_nodes'],1)
        self.assertEqual(used,{'Cast?'})
        self.assertEqual(tree['no']['name_test'],raw['no']['name_test'])


if __name__=='__main__':unittest.main()

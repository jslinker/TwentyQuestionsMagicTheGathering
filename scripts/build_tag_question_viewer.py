#!/usr/bin/env python3
"""Build a self-contained card/question review viewer outside the game bundle."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from generate_tree import (ROOT, load_semantic_questions, make_questions,
                           normal_deck_card_exclusion, validate_tree, validate_card_routes,
                           evaluate_name_test)
from improve_v2 import indices, score
from minimize_tag_set import PREFIX, used_tags
from question_review import load_review
from question_combinations import evaluate_card_test


PROPOSALS = [
    {'tag': 'army-in-a-can', 'label': 'Multiple creatures', 'status': 'draft',
     'question': 'Can one copy of this card give you two or more creatures, counting the card itself?',
     'help': 'Count a creature card itself along with any creatures it creates. A spell creating several creature tokens can also qualify.',
     'caution': 'Review optional effects, multiple faces, and delayed or repeatable token creation carefully.'},
    {'tag': 'cast-trigger', 'label': 'Casting triggers', 'status': 'draft',
     'question': 'Does it have or grant an ability that triggers when a spell is cast?',
     'help': 'Include casting this card itself, another spell, or an opponent’s spell. Keywords and granted abilities can contain the trigger.',
     'caution': ''},
    {'tag': 'combat-trick', 'label': 'Combat tricks', 'status': 'draft',
     'question': 'Can it help a creature survive combat or deal more combat damage?',
     'help': 'The source tag covers effects usable during combat to help a creature survive, destroy opposing creatures, or deal extra combat damage.',
     'caution': 'This is a functional classification. Check whether the wording is too broad or misses ways to affect combat.'},
    {'tag': 'prevent-attack', 'label': 'Preventing attacks', 'status': 'draft',
     'question': 'Can it make one or more creatures unable to attack?',
     'help': 'Include effects that prevent attacks entirely or prevent attacks against a particular player.',
     'caution': 'Check conditional restrictions and whether a card merely taps creatures or prevents damage.'},
    {'tag': 'hate', 'label': 'Targeted disruption', 'status': 'broad',
     'question': 'Does it interfere with a specific kind of card or action, such as artifacts, graveyards, or searching a library?',
     'help': 'The source category includes cards that interfere with colors, card types, zones, and other actions or strategies.',
     'caution': 'Broad and judgment-dependent. The examples may expose cases that do not fit a simple question.'},
    {'tag': 'cycle', 'label': 'Card cycles', 'status': 'knowledge',
     'question': 'Is it part of a cycle of related cards?',
     'help': 'A cycle is a group of related card designs, often with a version for each color.',
     'caution': 'Requires knowledge of other cards and set design; the answer may not be apparent from this card alone.'},
    {'tag': 'staple-with-sets-mechanic', 'label': 'Familiar effect, set mechanic', 'status': 'knowledge',
     'question': 'Is it a variation on a familiar card effect that uses one of its set’s main mechanics?',
     'help': 'For example, a familiar draw, removal, or counterspell effect adapted around a set mechanic.',
     'caution': '“Familiar” and “main mechanic” need interpretation. Review this as a design-knowledge question.'},
    {'tag': 'card-names', 'label': 'Naming properties', 'status': 'replace',
     'question': None,
     'help': 'This umbrella tag collects naming patterns, wordplay, references, and other name properties. There is no faithful single yes/no question yet.',
     'caution': 'Needs replacement with specific, answerable name questions. The displayed groups show the experimental tag assignments, not a finalized question.'},
]


def compact_card(card):
    faces = card.get('card_faces') or [card]
    return {'name': card['name'], 'id': card['oracle_id'], 'url': card.get('scryfall_uri', ''),
            'faces': [{'name': face.get('name', card['name']), 'type': face.get('type_line', ''),
                       'mana': face.get('mana_cost', ''), 'text': face.get('oracle_text', ''),
                       'image': (face.get('image_uris') or card.get('image_uris') or {}).get('normal', ''),
                       'pt': '/'.join(str(face[k]) for k in ('power','toughness')) if all(k in face for k in ('power','toughness')) else '',
                       'loyalty': face.get('loyalty'), 'defense': face.get('defense')}
                      for face in faces]}


def embedded_json(value):
    """Preserve arbitrary card text without allowing an HTML script terminator."""
    return json.dumps(value,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT.parent/'decision-tree-analysis/question-review/viewer.html')
    parser.add_argument('--tree', type=Path, default=ROOT/'decision-tree-v2.json')
    args = parser.parse_args()
    card_path=ROOT/'data/card-data.json'
    snapshot=max((ROOT/'data/snapshots').glob('oracle-tags-snapshot-*.json'))
    config=ROOT/'config/semantic-questions.json'
    cards=[c for c in json.loads(card_path.read_text()) if normal_deck_card_exclusion(c) is None]
    tree=json.loads(args.tree.read_text())
    semantic,_=load_semantic_questions(snapshot,config)
    questions=make_questions(cards,semantic,version='v2')
    tags=defaultdict(set)
    descriptions={}
    for row in json.loads(snapshot.read_text())['data']:
        tags[row['label']].update(row['oracle_ids'])
        if row.get('description'):descriptions[row['label']]=row['description']
    review=load_review()
    configured={entry['tag']:entry for entry in json.loads(config.read_text())['questions']}
    approved=review.get('approved_additions',[])
    original={q['tag']:q for q in PROPOSALS}
    raw_tags=used_tags(tree)
    active=sorted(raw_tags) if raw_tags else approved
    proposals=[]
    for tag in active:
        if tag in approved:
            entry=configured[tag]
            proposals.append({'tag':tag,'label':original.get(tag,{}).get('label',tag.replace('-',' ').capitalize()),
                              'status':'approved','question':entry['question'],
                              'help':entry.get('explanation',''),'caution':''})
        else:proposals.append(original[tag])
    present={q['tag'] for q in proposals}
    proposals.extend(original[r['tag']] for r in review['rejected'] if r['tag'] not in present)
    selected={q['tag'] for q in proposals}
    tag_masks={tag:sum(1<<i for i,c in enumerate(cards) if c['oracle_id'] in tags[tag]) for tag in selected}
    extra=[(lambda c,ids=tags[tag]:c['oracle_id'] in ids,PREFIX+tag) for tag in sorted(selected)]
    predicates=questions+extra
    validate_tree(tree,len(cards));validate_card_routes(cards,tree,predicates)
    predicate_by_question={text:fn for fn,text in predicates}
    contexts=defaultdict(list)
    leaves=0
    def walk(node,mask,path,ancestors):
        nonlocal leaves
        if 'question' not in node:
            ids=list(indices(mask))
            assert ids and all(cards[i]['name']==node['card_name'] for i in ids)
            assert len(ids)==node.get('record_count',1)
            leaves+=len(ids)
            return
        if node.get('phase')=='name':
            predicate=lambda card:evaluate_name_test(card['name'],node['name_test'])
        elif node.get('card_test'):
            predicate=lambda card:evaluate_card_test(card,node['card_test'])
        else:predicate=predicate_by_question[node['question']]
        yes=sum(1<<i for i in indices(mask) if predicate(cards[i]))
        no=mask^yes
        assert yes and no
        question=node['question']
        tag=question[len(PREFIX):] if question.startswith(PREFIX) else node.get('oracle_tag')
        if tag in selected:
            assert yes==mask&tag_masks[tag]
            contexts[tag].append({'path':path,'number':len(path)+1,'yes':list(indices(yes)),
                                  'no':list(indices(no)),'ancestors':ancestors})
        walk(node['yes'],yes,path+'Y',ancestors+[{'question':question,'answer':True}])
        walk(node['no'],no,path+'N',ancestors+[{'question':question,'answer':False}])
    walk(tree,(1<<len(cards))-1,'',[])
    assert leaves==len(cards)
    proposal_rows=[]
    review_reasons={r['tag']:r['reason'] for r in review['rejected']}
    for proposal in proposals:
        tag=proposal['tag']
        if tag in review_reasons:
            proposal={**proposal,'status':'rejected','caution':'Excluded after review: '+review_reasons[tag]}
        uses=contexts[tag]
        uses.sort(key=lambda c:(-len(c['yes'])-len(c['no']),c['path']))
        matches=list(indices(tag_masks[tag]))
        assert matches
        proposal_rows.append({**proposal,'source_description':descriptions.get(tag),
                              'matches':matches,'contexts':uses})
    payload={'questions':proposal_rows,'cards':[compact_card(c) for c in cards],
             'meta':{'records':len(cards),'tag_snapshot':snapshot.name,
                     'tree_sha256':hashlib.sha256(args.tree.read_bytes()).hexdigest(),
                     'card_data_sha256':hashlib.sha256(card_path.read_bytes()).hexdigest(),
                     'maximum_questions':score(tree)[0],
                     'validation':'Every candidate card route and every displayed branch split validated.'}}
    template=Path(__file__).with_name('tag_question_viewer.html').read_text()
    script=Path(__file__).with_name('tag_question_viewer.js').read_text()
    encoded=embedded_json(payload)
    html=template.replace('__REVIEW_DATA__',encoded).replace('__REVIEW_SCRIPT__',script)
    assert '__REVIEW_DATA__' not in html and '__REVIEW_SCRIPT__' not in html
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(html)
    summary={'file':str(args.output.resolve()),'bytes':len(html.encode()),'records':len(cards),
             'questions':[{q['tag']: {'matches':len(q['matches']),'contexts':len(q['contexts'])}} for q in proposal_rows],
             'tree_sha256':payload['meta']['tree_sha256'],'routes_validated':len(cards)}
    args.output.with_name('build-info.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary,indent=2))


if __name__=='__main__':main()

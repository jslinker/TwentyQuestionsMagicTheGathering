#!/usr/bin/env python3
"""Validate and package a saved tag experiment using approved player wording."""
import argparse
from collections import Counter
import copy
import hashlib
import json
from pathlib import Path

from generate_tree import (ROOT, annotate_flavor, calculate_tree_metrics,
                           load_semantic_questions, make_questions,
                           normal_deck_card_exclusion, validate_card_routes, validate_tree)
from improve_v2 import histogram, set_depths
from pipeline import BUILD_DIR, latest_tag_snapshot, package_site, write_json
from question_review import (REVIEW_PATH, annotate_question_metadata, load_review,
                             rejected_tags, validate_question_tags)

PREFIX='[Oracle tag] '


def prepare_candidate(candidate, entries, approved):
    """Change presentation metadata only; preserve every yes/no partition."""
    by_tag={entry['tag']:entry for entry in entries}
    by_question={entry['question']:entry for entry in entries}
    approved=set(approved)
    validate_question_tags(by_tag)
    tree=copy.deepcopy(candidate)
    adopted=set()
    def walk(node):
        if 'question' not in node:return
        question=node['question']
        if question.startswith(PREFIX):
            tag=question[len(PREFIX):]
            validate_question_tags({tag})
            if tag not in by_tag or tag not in approved:
                raise ValueError(f'Candidate uses an unapproved addition: {tag}')
            node['question']=by_tag[tag]['question']
            adopted.add(tag)
        elif node.get('phase')!='name' and question in by_question:
            tag=by_question[question]['tag']
            if tag in approved:adopted.add(tag)
        if node.get('oracle_tag'):validate_question_tags({node['oracle_tag']})
        walk(node['yes']);walk(node['no'])
    walk(tree)
    annotate_question_metadata(tree,entries)
    set_depths(tree)
    if histogram(tree)!=histogram(candidate):
        raise ValueError('Question presentation unexpectedly changed candidate depth')
    return tree,adopted


def semantic_summary(tree):
    stats=Counter(semantic_fallback_leaves=0,records_entering_name_phase=0,
                  distinct_names_entering_name_phase=0,name_question_nodes=0)
    used=set()
    def collect(node):
        if 'question' not in node:
            return [node['card_name']]*node.get('record_count',1)
        stats['name_question_nodes']+=1
        return collect(node['yes'])+collect(node['no'])
    def walk(node):
        if node.get('phase')=='name':
            names=collect(node)
            stats['semantic_fallback_leaves']+=1
            stats['records_entering_name_phase']+=len(names)
            stats['distinct_names_entering_name_phase']+=len(set(names))
            return {'remainingPossibleCardNames':names,'depth':node['depth']}
        if 'question' not in node:return node
        used.add(node['question'])
        return {**node,'yes':walk(node['yes']),'no':walk(node['no'])}
    semantic=walk(tree)
    return calculate_tree_metrics(semantic),dict(stats),used


def adopt_candidate(candidate_path, *, snapshot=None, expected_max_depth=None, source_report=None):
    candidate_path=Path(candidate_path).resolve()
    snapshot=Path(snapshot or latest_tag_snapshot()).resolve()
    card_path=ROOT/'data/card-data.json'
    config_path=ROOT/'config/semantic-questions.json'
    config=json.loads(config_path.read_text())
    review=load_review()
    approved=set(review.get('approved_additions',[]))
    candidate=json.loads(candidate_path.read_text())
    all_cards=json.loads(card_path.read_text())
    cards=[c for c in all_cards if normal_deck_card_exclusion(c) is None]
    semantic,provenance=load_semantic_questions(snapshot,config_path)
    questions=make_questions(cards,semantic,version='v2')
    aliases=[(fn,PREFIX+entry['tag']) for (fn,_),entry in zip(semantic,config['questions'])
             if entry['tag'] in approved]
    validate_tree(candidate,len(cards))
    validate_card_routes(cards,candidate,questions+aliases)
    tree,adopted=prepare_candidate(candidate,config['questions'],approved)
    source=json.loads(Path(source_report).read_text()) if source_report else None
    if source and set(source['tags'])!=adopted:
        raise ValueError('Candidate additions differ from the experiment report')
    validate_tree(tree,len(cards))
    validate_card_routes(cards,tree,questions)
    metrics=calculate_tree_metrics(tree)
    if expected_max_depth is not None and metrics['maximum_depth']!=expected_max_depth:
        raise ValueError(f"Expected maximum {expected_max_depth}; got {metrics['maximum_depth']}")
    if source:
        after=source['after']
        if metrics['maximum_depth']!=after['maximum_questions'] or abs(metrics['average_depth']-after['average_questions'])>0.0001:
            raise ValueError('Candidate depths differ from the saved experiment report')
    phase,fallback,used=semantic_summary(tree)
    baseline_path=ROOT/'decision-tree-v2.json'
    baseline=json.loads(baseline_path.read_text())
    adoption={'candidate_sha256':hashlib.sha256(candidate_path.read_bytes()).hexdigest(),
              'baseline_sha256':hashlib.sha256(baseline_path.read_bytes()).hexdigest(),
              'baseline_metrics':calculate_tree_metrics(baseline),
              'added_tags':sorted(adopted),'excluded_tags':sorted(rejected_tags()),
              'card_routes_validated':len(cards),'preserved_candidate_partitions':True,
              'expected_maximum_depth':expected_max_depth,
              'optimizer_settings':source.get('settings') if source else None,
              'source_input_fingerprint':source.get('input_fingerprint') if source else None,
              'global_optimality_proven':False}
    if source_report:adoption['source_report_sha256']=hashlib.sha256(Path(source_report).read_bytes()).hexdigest()
    metrics.update(version='v2',card_data=card_path.name,included_records=len(cards),
                   excluded_records=len(all_cards)-len(cards),available_questions=len(questions),
                   questions_used=len(used),semantic_provenance=provenance,
                   semantic_phase=phase,name_fallback=fallback,
                   mana_value_group_family={'values':sorted({c['cmc'] for c in cards}),
                      'distinct_partitions':(1<<(len({c['cmc'] for c in cards})-1))-1},
                   semantic_questions=[{'tag':entry['tag'],'question':text,
                       'matching_included_records':sum(bool(fn(c)) for c in cards),'used_in_tree':text in used}
                       for (fn,text),entry in zip(semantic,config['questions'])],
                   candidate_adoption=adoption)
    annotate_flavor(tree)
    write_json(BUILD_DIR/'decision-tree-v2.json',tree)
    write_json(BUILD_DIR/'build-metrics-v2.json',metrics,indent=2)
    package_site(snapshot)
    print(f"Adopted {len(adopted)} approved tags: maximum {metrics['maximum_depth']}, "
          f"average {metrics['average_depth']}; all {len(cards):,} card routes validated.")
    return metrics


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate',type=Path,required=True)
    parser.add_argument('--snapshot',type=Path)
    parser.add_argument('--source-report',type=Path)
    parser.add_argument('--expected-max-depth',type=int)
    args=parser.parse_args()
    adopt_candidate(args.candidate,snapshot=args.snapshot,source_report=args.source_report,
                    expected_max_depth=args.expected_max_depth)


if __name__=='__main__':main()

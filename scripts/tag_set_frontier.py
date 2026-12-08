#!/usr/bin/env python3
"""Compose small, route-validated tag sets from saved regional certificates."""
import argparse
import copy
import hashlib
import json
from pathlib import Path

from experiment_all_tags import metrics, replace, write
from generate_tree import (ROOT, load_semantic_questions, make_questions,
                           normal_deck_card_exclusion, validate_card_routes, validate_tree)
from improve_v2 import score, set_depths
from minimize_tag_set import PREFIX, minimum_union_cover, used_tags
from collections import defaultdict


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--experiment',type=Path,required=True)
    parser.add_argument('--extra-seeds',type=Path,nargs='*',default=[])
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=False)
    source_report=json.loads((args.experiment/'report.json').read_text())
    baseline_path=ROOT/'decision-tree-v2.json'
    baseline=json.loads(baseline_path.read_text())
    source_paths=[baseline_path]+sorted(args.experiment.glob('*-tree.json'))+args.extra_seeds
    sources=[json.loads(p.read_text()) for p in source_paths]
    regions=source_report['regions']
    def at(tree,path):
        for a in path:tree=tree['yes' if a=='Y' else 'no']
        return tree
    menus=[]
    for region in regions:
        unique={}
        for tree in sources:
            node=at(tree,region['path'])
            req=frozenset(used_tags(node))
            if req not in unique or score(node)<score(unique[req]):unique[req]=node
        menus.append([(req,tree,score(tree)) for req,tree in unique.items()])
    card_path=ROOT/'data/card-data.json'
    cards=[c for c in json.loads(card_path.read_text()) if normal_deck_card_exclusion(c) is None]
    snapshot=max((ROOT/'data/snapshots').glob('oracle-tags-snapshot-*.json'))
    config=ROOT/'config/semantic-questions.json'
    semantic,_=load_semantic_questions(snapshot,config)
    questions=make_questions(cards,semantic,version='v2')
    tags=defaultdict(set)
    for row in json.loads(snapshot.read_text())['data']:tags[row['label']].update(row['oracle_ids'])
    results=[]
    for cap in [26,25,24,23,22]:
        groups=[[req for req,_,s in menu if len(region['path'])+s[0]<=cap]
                for region,menu in zip(regions,menus)]
        selected,stats=minimum_union_cover(groups)
        if selected is None:continue
        chosen=set(selected)
        tree=copy.deepcopy(baseline)
        per_region=[]
        for region,menu in zip(regions,menus):
            req,node,s=min((o for o in menu if o[0]<=chosen),key=lambda o:o[2])
            tree=replace(tree,region['path'],node)
            per_region.append({'path':region['path'],'tags_used':sorted(req),
                               'maximum_questions':len(region['path'])+s[0]})
        set_depths(tree)
        actual=used_tags(tree)
        assert actual<=chosen
        qq=questions+[(lambda c,ids=tags[t]:c['oracle_id'] in ids,PREFIX+t) for t in sorted(actual)]
        validate_tree(tree,len(cards));validate_card_routes(cards,tree,qq)
        m=metrics(tree)
        assert m['maximum_questions']<=cap
        write(args.output/f'max-{cap}-tree.json',tree)
        write(args.output/f'max-{cap}-tags.json',sorted(actual))
        # Show the conditional removal witnesses in the measured certificate menu.
        ablations=[]
        for tag in sorted(actual):
            allowed=actual-{tag}
            worst=[]
            for region,menu in zip(regions,menus):
                req,node,s=min((o for o in menu if o[0]<=allowed),key=lambda o:o[2])
                height=len(region['path'])+s[0]
                if height>cap:worst.append({'path':region['path'],'maximum_questions':height})
            ablations.append({'tag':tag,'branches_exceeding_target_without_it':worst})
        result={'target_maximum':cap,'tag_count':len(actual),'tags':sorted(actual),'metrics':m,
                'cover_search':stats,'regions':per_region,'conditional_ablations':ablations,
                'all_record_routes_correct':True,'records_checked':len(cards)}
        results.append(result)
        print(f'Cap {cap}: {len(actual)} tags; {sorted(actual)}; {m}',flush=True)
    report={'scope':'Exact minimum tag count among these saved, measured regional certificate trees. '
                    'Published outer branches fixed. All tags previously competed as singleton predicates; '
                    'multi-tag options come from pruning, rebuilding and substitution experiments. '
                    'This is not a proof of the globally smallest tag set or globally shallowest tree.',
            'published':metrics(baseline),'frontier':results,
            'sources':{str(p.resolve()):hashlib.sha256(p.read_bytes()).hexdigest() for p in source_paths},
            'global_minimum_proven':False}
    write(args.output/'report.json',report)
    lines=['SMALLEST VERIFIED TAG SETS: DEPTH FRONTIER','',report['scope'],'',
           'Tag count | maximum questions | average questions | records over 20']
    for r in results:
        m=r['metrics']
        lines.append(f'{r["tag_count"]} | {m["maximum_questions"]} | {m["average_questions"]:.4f} | {m["records_over_20_questions"]}')
    lines += ['', 'All questions exclude the final card guess. Every candidate routed against every included card.', '']
    for r in results:
        lines += [f'{r["tag_count"]} TAGS / MAXIMUM {r["metrics"]["maximum_questions"]} QUESTIONS']+r['tags']+['']
    (args.output/'report.txt').write_text('\n'.join(lines)+'\n')


if __name__=='__main__':main()

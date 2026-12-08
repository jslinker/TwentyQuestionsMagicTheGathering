#!/usr/bin/env python3
"""Paired tag/lookahead experiment with fixed width, inputs and branch pools."""
import argparse
from collections import defaultdict
import copy
import hashlib
import json
from pathlib import Path
import time

from experiment_all_tags import local_model, metrics, replace, write
from generate_tree import (ROOT, load_semantic_questions, make_questions,
                           normal_deck_card_exclusion, validate_card_routes, validate_tree)
from improve_v2 import LocalOptimizer, histogram, score, set_depths
from minimize_tag_set import PREFIX, attach_tests, used_tags
from question_combinations import evaluate_card_test


def interaction(control_before, control_after, tag_before, tag_after):
    """Positive values mean the tag advantage grew beyond the control gain."""
    return ((control_after-tag_after)-(control_before-tag_before))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--mask-cache',type=Path,required=True)
    parser.add_argument('--width',type=int,default=6)
    parser.add_argument('--levels',type=int,nargs='+',default=[2,3])
    parser.add_argument('--singleton-regions',type=int,default=6)
    parser.add_argument('--max-pool',type=int,default=128)
    parser.add_argument('--exact-limit',type=int,default=8)
    args=parser.parse_args()
    if args.levels!=sorted(set(args.levels)) or len(args.levels)<2:
        parser.error('levels must be an ascending unique list with at least two entries')
    args.output.mkdir(parents=True,exist_ok=False)
    started=time.monotonic()
    baseline_path=ROOT/'decision-tree-v2.json'
    card_path=ROOT/'data/card-data.json'
    snapshot=max((ROOT/'data/snapshots').glob('oracle-tags-snapshot-*.json'))
    config=ROOT/'config/semantic-questions.json'
    baseline=json.loads(baseline_path.read_text())
    cards=[c for c in json.loads(card_path.read_text()) if normal_deck_card_exclusion(c) is None]
    semantic,_=load_semantic_questions(snapshot,config)
    questions=make_questions(cards,semantic,version='v2')
    fingerprint=hashlib.sha256(card_path.read_bytes()+snapshot.read_bytes()+config.read_bytes()+
        (ROOT/'scripts/generate_tree.py').read_bytes()+(ROOT/'scripts/question_combinations.py').read_bytes()).hexdigest()
    cache=json.loads(args.mask_cache.read_text())
    if cache['fingerprint']!=fingerprint:raise ValueError('Stale mask cache')
    masks=[int(m,16) for m in cache['masks']]
    analysis=ROOT.parent/'decision-tree-analysis'
    eight_path=analysis/'minimal-tag-final/candidate-tree.json'
    eight=json.loads(eight_path.read_text())
    recommended=used_tags(eight)
    all_seed_path=analysis/'all-tags-experiment/all_tags_local-tree.json'
    all_seed=json.loads(all_seed_path.read_text())
    tags=defaultdict(set)
    for row in json.loads(snapshot.read_text())['data']:tags[row['label']].update(row['oracle_ids'])
    configured={q['tag'] for q in json.loads(config.read_text())['questions']}
    available=set(tags)-configured
    def predicates(labels):
        return questions+[(lambda c,ids=tags[t]:c['oracle_id'] in ids,PREFIX+t) for t in sorted(labels)]
    router=LocalOptimizer(cards,questions,masks)
    regions=[]
    def discover(node,mask,path):
        if 'question' not in node:return
        if mask.bit_count()<=args.max_pool:
            if len(path)+score(node)[0]>20:regions.append((path,mask,node))
            return
        yes=router.yes_mask(node,mask)
        discover(node['yes'],yes,path+'Y');discover(node['no'],mask^yes,path+'N')
    discover(baseline,(1<<len(cards))-1,'')
    regions.sort(key=lambda r:(-len(r[0])-score(r[2])[0],r[0]))
    def at(tree,path):
        for a in path:tree=tree['yes' if a=='Y' else 'no']
        return tree
    models=[]
    for path,mask,old in regions:
        cc,qq,mm=local_model(cards,questions,masks,mask)
        tests={}
        def collect(n):
            if 'question' not in n:return
            if n.get('card_test'):tests[n['question']]=n['card_test']
            collect(n['yes']);collect(n['no'])
        collect(old)
        full=(1<<len(cc))-1
        known={min(m,full^m) for m in mm}
        for text,test in tests.items():
            bits=sum(1<<i for i,c in enumerate(cc) if evaluate_card_test(c,test))
            if bits and bits!=full and min(bits,full^bits) not in known:
                qq.append((lambda c,test=test:evaluate_card_test(c,test),text));mm.append(bits)
                known.add(min(bits,full^bits))
        tag_bits={tag:sum(1<<i for i,c in enumerate(cc) if c['oracle_id'] in tags[tag]) for tag in available}
        models.append((cc,qq,mm,tests,tag_bits))
    print(f'{len(regions)} fixed regions; width {args.width}; levels {args.levels}; '
          f'{len(available)} unused tags; exact pools <= {args.exact_limit}',flush=True)
    result_cache={}
    timings=defaultdict(float)
    def solve(ri,labels,incumbent=None,cache_result=True):
        labels=frozenset(labels)
        key=ri,labels
        if cache_result and key in result_cache:return result_cache[key]
        cc,qq,mm,tests,tag_bits=models[ri]
        qq=list(qq);mm=list(mm)
        full=(1<<len(cc))-1
        seen={min(m,full^m) for m in mm}
        for tag in sorted(labels):
            bits=tag_bits[tag]
            if not bits or bits==full or min(bits,full^bits) in seen:continue
            seen.add(min(bits,full^bits))
            qq.append((lambda c,ids=tags[tag]:c['oracle_id'] in ids,PREFIX+tag));mm.append(bits)
        opt=LocalOptimizer(cc,qq,mm,width=args.width,lookahead=max(args.levels),exact_limit=args.exact_limit)
        best=regions[ri][2]
        for seed in [at(eight,regions[ri][0]),at(all_seed,regions[ri][0]),incumbent]:
            if seed is not None and used_tags(seed)<=labels and score(seed)<score(best):best=seed
        rows={}
        for level in args.levels:
            t=time.monotonic()
            raw=attach_tests(opt.solve(full,level),tests)
            seconds=time.monotonic()-t
            timings[level]+=seconds
            if score(raw)<score(best):best=raw
            rows[level]={'tree':best,'metrics':metrics(best),'raw_metrics':metrics(raw),'seconds':seconds}
        opt.solve.cache_clear();opt.splits.cache_clear()
        if cache_result:result_cache[key]=rows
        return rows
    def compose(region_trees):
        tree=copy.deepcopy(baseline)
        for (path,_,_),replacement in zip(regions,region_trees):tree=replace(tree,path,replacement)
        set_depths(tree)
        return tree
    primary={}
    for label,allowed in [('current_questions',set()),('recommended_eight',recommended),('all_tags',available)]:
        buckets={level:[] for level in args.levels}
        summaries=[]
        for ri,(path,mask,old) in enumerate(regions):
            cases=solve(ri,allowed)
            for level in args.levels:buckets[level].append(cases[level]['tree'])
            summaries.append({'path':path,'records':mask.bit_count(),'levels':{
                str(level):{k:v for k,v in cases[level].items() if k!='tree'} for level in args.levels}})
            if ri%10==0:print(f'{label}: region {ri+1}/{len(regions)}',flush=True)
        primary[label]={}
        for level,trees in buckets.items():
            tree=compose(trees)
            validate_tree(tree,len(cards));validate_card_routes(cards,tree,predicates(allowed))
            write(args.output/f'{label}-lookahead-{level}-tree.json',tree)
            primary[label][str(level)]=metrics(tree)
        write(args.output/f'{label}-regions.json',summaries)
        write(args.output/'progress.json',primary)
    # Every singleton label competes on the same deepest disjoint sample.
    samples=[]
    for ri in range(min(args.singleton_regions,len(regions))):
        path,mask,old=regions[ri]
        cc,qq,mm,tests,tag_bits=models[ri]
        full=(1<<len(cc))-1
        known={min(m,full^m) for m in mm}
        aliases=defaultdict(list)
        for tag,bits in tag_bits.items():
            canonical=min(bits,full^bits)
            if bits and bits!=full and canonical not in known:aliases[canonical].append(tag)
        controls=solve(ri,set())
        options=[]
        for j,labels in enumerate(sorted(aliases.values(),key=lambda a:min(a))):
            tag=min(labels)
            cases=solve(ri,{tag},cache_result=False)
            first,last=args.levels[0],args.levels[-1]
            b,a=cases[first]['metrics'],cases[last]['metrics']
            cb,ca=controls[first]['metrics'],controls[last]['metrics']
            options.append({'tag':tag,'equivalent_labels':sorted(labels),
                'levels':{str(l):{k:v for k,v in cases[l].items() if k!='tree'} for l in args.levels},
                'height_improvement':b['maximum_questions']-a['maximum_questions'],
                'height_interaction':interaction(cb['maximum_questions'],ca['maximum_questions'],b['maximum_questions'],a['maximum_questions']),
                'average_interaction':interaction(cb['average_questions'],ca['average_questions'],b['average_questions'],a['average_questions'])})
        options.sort(key=lambda o:(-o['height_interaction'],-o['average_interaction'],o['tag']))
        samples.append({'path':path,'records':len(cc),'published_maximum_questions':len(path)+score(old)[0],
                        'controls':{str(l):controls[l]['metrics'] for l in args.levels},'tags':options})
        write(args.output/'single-tag-comparison.json',samples)
        print(f'Singletons: sample {ri+1}/{min(args.singleton_regions,len(regions))}; '
              f'{len(options)} distinct partitions; {sum(o["height_interaction"]>0 for o in options)} positive height interactions',flush=True)
    # Re-test whether deeper lookahead makes an eight-tag label dispensable.
    ablations=[]
    for removed in sorted(recommended):
        allowed=recommended-{removed}
        buckets={l:[] for l in args.levels}
        for ri,(path,_,_) in enumerate(regions):
            original=solve(ri,recommended)
            affected=any(removed in used_tags(original[l]['tree']) for l in args.levels)
            cases=solve(ri,allowed) if affected else original
            for l in args.levels:buckets[l].append(cases[l]['tree'])
        row={'removed_tag':removed,'levels':{}}
        for l,trees in buckets.items():
            tree=compose(trees)
            validate_tree(tree,len(cards));validate_card_routes(cards,tree,predicates(allowed))
            row['levels'][str(l)]=metrics(tree)
            if metrics(tree)['maximum_questions']<=22:
                write(args.output/f'without-{removed}-lookahead-{l}-tree.json',tree)
        ablations.append(row)
        write(args.output/'ablations.json',ablations)
        print(f'Drop {removed}: '+str({l:m['maximum_questions'] for l,m in row['levels'].items()}),flush=True)
    report={'settings':{k:str(v) if isinstance(v,Path) else v for k,v in vars(args).items()},
            'primary':primary,'ablations':ablations,'solver_seconds_by_level':dict(timings),
            'regions':len(regions),'singleton_sample_regions':len(samples),
            'single_tag_partitions_evaluated':sum(len(s['tags']) for s in samples),
            'all_unused_labels_considered':len(available),'recommended_tags':sorted(recommended),
            'inputs':{str(p.relative_to(ROOT.parent)):hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in [baseline_path,card_path,snapshot,config,eight_path,all_seed_path,
                                Path(__file__),ROOT/'scripts/improve_v2.py',ROOT/'scripts/generate_tree.py',
                                ROOT/'scripts/question_combinations.py']},
            'scope':'Same published outer branches and disjoint pools, candidate width and exact threshold. '
                    'Only lookahead depth changes. Original/compatible saved incumbents and shallower results '
                    'are retained on ties or regressions. Raw proposals are recorded separately. '
                    'Single-tag interaction subtracts the matched current-question control improvement. '
                    'Singleton results are for the deepest sampled branches, not a global tag ranking. '
                    'All saved trees validated against every card record. Global optimality unproven.',
            'elapsed_seconds':time.monotonic()-started}
    write(args.output/'report.json',report)
    lines=['TAG / LOOKAHEAD INTERACTION EXPERIMENT','',report['scope'],'',
           'Configuration | lookahead | max questions | average | records over 20']
    for label,levels in primary.items():
        for l,m in levels.items():lines.append(f'{label} | {l} | {m["maximum_questions"]} | {m["average_questions"]:.4f} | {m["records_over_20_questions"]}')
    lines+=['','POSITIVE SINGLE-TAG HEIGHT INTERACTIONS (beyond matched control)']
    for sample in samples:
        for o in sample['tags'][:8]:
            if o['height_interaction']<=0:continue
            lines.append(f'{sample["path"]}: {o["tag"]}; extra tag advantage {o["height_interaction"]}; '
                         f'heights '+str({l:m['metrics']['maximum_questions'] for l,m in o['levels'].items()}))
    (args.output/'report.txt').write_text('\n'.join(lines)+'\n')
    print('\n'.join(lines),flush=True)


if __name__=='__main__':main()

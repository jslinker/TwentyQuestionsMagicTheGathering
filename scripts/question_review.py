"""Persisted player-question review decisions for practical tag experiments."""
import json
from pathlib import Path

REVIEW_PATH=Path(__file__).resolve().parent.parent/'config/tag-question-review.json'


def load_review(path=REVIEW_PATH):
    return json.loads(Path(path).read_text()) if Path(path).exists() else {'rejected':[], 'excluded_aliases':[]}


def rejected_tags(path=REVIEW_PATH):
    review=load_review(path)
    return {r['tag'] for r in review['rejected']} | set(review.get('excluded_aliases',[]))


def validate_question_tags(labels, *, allow_rejected=False, review_path=REVIEW_PATH):
    blocked=set(labels)&rejected_tags(review_path)
    if blocked and not allow_rejected:
        raise ValueError('Player review excluded these question tags: '+', '.join(sorted(blocked))+
                         '. Use an allowlist excluding them; --allow-rejected-for-analysis is only for historical benchmarks.')
    return blocked


def annotate_question_metadata(tree, entries):
    """Attach configured tag identities and explanations without changing splits."""
    by_question={entry['question']:entry for entry in entries}
    def walk(node):
        if 'question' not in node:return
        entry=by_question.get(node['question'])
        if entry is not None and node.get('phase')!='name':
            node['oracle_tag']=entry['tag']
            explanation=entry.get('explanation')
            if explanation:node['explanation']=explanation
            else:node.pop('explanation',None)
        walk(node['yes']);walk(node['no'])
    walk(tree)
    return tree

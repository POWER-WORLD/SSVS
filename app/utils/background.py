import logging
from concurrent.futures import ThreadPoolExecutor
from flask import current_app
from app.models import db
from app.models.submission import Submission
from app.models.platform_profile import PlatformProfile
from app.extractors import extract_all_profiles
from app.scoring_engine.formula_evaluator import FormulaEvaluator
from app.storage import DynamicDocumentRepository

logger = logging.getLogger(__name__)
_executor = ThreadPoolExecutor(max_workers=4)

_PLATFORM_BINDING_ALIASES = (
    ('leetcode', ('leetcode',)),
    ('codechef', ('codechef',)),
    ('codeforces', ('codeforces',)),
    ('github', ('github',)),
    ('hackerrank', ('hackerrank',)),
    ('gfg', ('gfg', 'geeks')),
    ('atcoder', ('atcoder',)),
    ('interviewbit', ('interviewbit',)),
    ('kaggle', ('kaggle',)),
    ('spoj', ('spoj',)),
    ('codingninjas', ('codingninjas', 'coding_ninjas', 'naukri', 'code360')),
    ('cses', ('cses',)),
    ('topcoder', ('topcoder',)),
)


def _resolve_platform_handles(sub: Submission) -> dict:
    """Resolve platform handles from dynamic submission responses stored in MongoDB."""
    handles = {}
    for item in sub.get_response_items():
        binding = (item.get('platform_metric_binding') or '').lower()
        text_val = (item.get('value_text') or '').strip()
        if not binding or not text_val:
            continue
        for platform_key, tokens in _PLATFORM_BINDING_ALIASES:
            if any(token in binding for token in tokens):
                handles[platform_key] = text_val
                break
    return handles


def _build_platform_records(sub: Submission, stats):
    """Build fixed-schema PlatformProfile records (Neon) and dynamic raw payloads (MongoDB)."""
    stats_dict = stats.to_dict()
    specs = []

    if stats.leetcode:
        specs.append(('leetcode', stats.leetcode, {
            'problems_solved': stats.leetcode.total_solved,
            'contest_rating': stats.leetcode.contest_rating,
            'global_rank': stats.leetcode.global_rank,
            'stars_or_badges': stats.leetcode.badges_count,
        }))
    if stats.codechef:
        specs.append(('codechef', stats.codechef, {
            'problems_solved': stats.codechef.problems_solved,
            'contest_rating': float(stats.codechef.current_rating),
            'highest_rating': float(stats.codechef.highest_rating),
            'global_rank': stats.codechef.global_rank,
            'stars_or_badges': stats.codechef.stars,
        }))
    if stats.codeforces:
        specs.append(('codeforces', stats.codeforces, {
            'problems_solved': stats.codeforces.problems_solved,
            'contest_rating': float(stats.codeforces.rating),
            'highest_rating': float(stats.codeforces.max_rating),
            'stars_or_badges': 1 if stats.codeforces.rating > 1400 else 0,
        }))
    if stats.github:
        specs.append(('github', stats.github, {
            'problems_solved': stats.github.public_repos,
            'contest_rating': float(stats.github.contributions_year),
            'stars_or_badges': stats.github.stars_earned,
        }))
    if stats.hackerrank:
        specs.append(('hackerrank', stats.hackerrank, {
            'problems_solved': stats.hackerrank.problems_solved,
            'stars_or_badges': stats.hackerrank.badges_count,
        }))
    if stats.gfg:
        specs.append(('gfg', stats.gfg, {
            'problems_solved': stats.gfg.problems_solved,
            'contest_rating': float(stats.gfg.coding_score),
            'score': float(stats.gfg.coding_score),
        }))
    if stats.atcoder:
        specs.append(('atcoder', stats.atcoder, {
            'problems_solved': stats.atcoder.problems_solved,
            'contest_rating': float(stats.atcoder.current_rating),
            'highest_rating': float(stats.atcoder.highest_rating),
            'global_rank': stats.atcoder.global_rank,
        }))
    if stats.interviewbit:
        specs.append(('interviewbit', stats.interviewbit, {
            'problems_solved': stats.interviewbit.problems_solved,
            'contest_rating': float(stats.interviewbit.score),
            'global_rank': stats.interviewbit.global_rank,
            'score': float(stats.interviewbit.score),
        }))
    if stats.kaggle:
        specs.append(('kaggle', stats.kaggle, {
            'problems_solved': stats.kaggle.competitions_count,
            'stars_or_badges': stats.kaggle.total_medals,
        }))
    if stats.spoj:
        specs.append(('spoj', stats.spoj, {
            'problems_solved': stats.spoj.problems_solved,
            'contest_rating': float(stats.spoj.points),
            'global_rank': stats.spoj.world_rank,
            'score': float(stats.spoj.points),
        }))
    if stats.codingninjas:
        specs.append(('codingninjas', stats.codingninjas, {
            'problems_solved': stats.codingninjas.problems_solved,
            'contest_rating': float(stats.codingninjas.coding_score),
            'global_rank': stats.codingninjas.global_rank,
            'stars_or_badges': stats.codingninjas.badges_count,
            'score': float(stats.codingninjas.coding_score),
        }))
    if stats.cses:
        specs.append(('cses', stats.cses, {
            'problems_solved': stats.cses.problems_solved,
        }))
    if stats.topcoder:
        specs.append(('topcoder', stats.topcoder, {
            'problems_solved': stats.topcoder.problems_solved,
            'contest_rating': float(stats.topcoder.rating),
            'highest_rating': float(stats.topcoder.highest_rating),
        }))

    orm_profiles = []
    mongo_payloads = []
    for platform_name, stat_obj, metrics in specs:
        raw_payload = stats_dict.get(platform_name) or {}
        extraction_status = 'simulated' if stat_obj.is_simulated else 'success'
        orm_profiles.append(PlatformProfile(
            submission_id=sub.id,
            platform_name=platform_name,
            username=stat_obj.username,
            profile_url=stat_obj.profile_url,
            avatar_url=stat_obj.avatar_url,
            extraction_status=extraction_status,
            **metrics,
        ))
        mongo_payloads.append({
            'platform_name': platform_name,
            'username': stat_obj.username,
            'extraction_status': extraction_status,
            'raw_data': raw_payload,
        })

    return orm_profiles, mongo_payloads


def _process_submission_job(app, submission_id: int):
    """Background worker job to extract statistics and calculate scores."""
    with app.app_context():
        sub = db.session.get(Submission, submission_id)
        if not sub:
            return

        try:
            sub.status = 'extracting'
            db.session.commit()

            handles = _resolve_platform_handles(sub)
            stats = extract_all_profiles(
                handles,
                cgpa=float(sub.cgpa or 0.0),
                backlogs=int(sub.backlogs or 0),
            )

            PlatformProfile.query.filter_by(submission_id=sub.id).delete()
            orm_profiles, mongo_payloads = _build_platform_records(sub, stats)

            DynamicDocumentRepository.save_platform_payloads(
                submission_id=sub.id,
                submission_uuid=sub.uuid,
                form_id=sub.form_id,
                payloads=mongo_payloads,
            )

            for prof in orm_profiles:
                db.session.add(prof)

            sub.status = 'scoring'
            db.session.commit()

            FormulaEvaluator.update_form_ranks_and_leaderboard(sub.form_id)

            sub.status = 'completed'
            db.session.commit()

        except Exception as e:
            logger.exception("Error processing background submission: %s", e)
            db.session.rollback()
            sub = db.session.get(Submission, submission_id)
            if sub:
                sub.status = 'failed'
                sub.error_message = str(e)
                db.session.commit()


def queue_submission_processing(submission_id: int):
    """Queue asynchronous background processing for a submission."""
    app = current_app._get_current_object()
    _executor.submit(_process_submission_job, app, submission_id)

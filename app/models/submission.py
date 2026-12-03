import uuid
from datetime import datetime, timezone
from app.models import db
from app.storage import DynamicDocumentRepository


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Submission(db.Model):
    """Fixed-schema candidate submission metadata stored in Neon PostgreSQL.
    Dynamic per-form answers are stored in MongoDB (submission_responses).
    """
    __tablename__ = 'submissions'

    id = db.Column(db.Integer, primary_key=True)
    uuid = db.Column(db.String(36), unique=True, nullable=False, default=lambda: str(uuid.uuid4()), index=True)
    form_id = db.Column(db.Integer, db.ForeignKey('forms.id'), nullable=False, index=True)

    # Core student identification & academic fields
    student_name = db.Column(db.String(150), nullable=False, index=True)
    roll_number = db.Column(db.String(80), nullable=False, index=True)
    email = db.Column(db.String(150), nullable=False, index=True)
    phone = db.Column(db.String(30), nullable=True)
    department = db.Column(db.String(100), nullable=True, default='Computer Science')
    semester = db.Column(db.String(20), nullable=True, default='6')
    batch = db.Column(db.String(20), nullable=True, default='2026')
    cgpa = db.Column(db.Float, nullable=True, default=0.0)
    backlogs = db.Column(db.Integer, nullable=True, default=0)

    # Execution status: 'pending', 'extracting', 'scoring', 'completed', 'failed'
    status = db.Column(db.String(30), default='pending', index=True)
    error_message = db.Column(db.Text, nullable=True)
    ip_address = db.Column(db.String(50), nullable=True)

    submitted_at = db.Column(db.DateTime, default=utc_now, index=True)
    updated_at = db.Column(db.DateTime, default=utc_now, onupdate=utc_now)

    # Teacher Moderation & Verification
    verification_status = db.Column(db.String(30), default='verified', index=True)
    teacher_remarks = db.Column(db.Text, nullable=True)
    manual_score_adjustment = db.Column(db.Float, default=0.0)
    last_modified_by = db.Column(db.String(150), nullable=True)

    # Fixed relational relationships
    platform_profiles = db.relationship('PlatformProfile', backref='submission', lazy='dynamic', cascade='all, delete-orphan')
    calculated_scores = db.relationship('CalculatedScore', backref='submission', lazy='dynamic', cascade='all, delete-orphan')

    @property
    def platform_profiles_list(self):
        if hasattr(self, '_preloaded_profiles') and self._preloaded_profiles is not None:
            return self._preloaded_profiles
        return self.platform_profiles.all()

    @classmethod
    def preload_for_list(cls, submissions):
        """Batch loads profiles, latest scores, and MongoDB dynamic documents to eliminate N+1 queries."""
        if not submissions:
            return submissions
        sub_ids = [s.id for s in submissions]
        from app.models.platform_profile import PlatformProfile
        from app.models.scoring import CalculatedScore
        from collections import defaultdict

        profiles = PlatformProfile.query.filter(PlatformProfile.submission_id.in_(sub_ids)).all()
        mongo_payloads_map = DynamicDocumentRepository.get_platform_payloads_batch(sub_ids)
        mongo_breakdowns_map = DynamicDocumentRepository.get_score_breakdowns_batch(sub_ids)
        mongo_responses_map = DynamicDocumentRepository.get_submission_responses_batch(sub_ids)

        profiles_map = defaultdict(list)
        for p in profiles:
            sub_payloads = mongo_payloads_map.get(p.submission_id, {})
            p_key = (p.platform_name or '').lower()
            if p_key in sub_payloads:
                p._mongo_raw_data = sub_payloads[p_key]
            profiles_map[p.submission_id].append(p)

        scores = CalculatedScore.query.filter(CalculatedScore.submission_id.in_(sub_ids)).order_by(CalculatedScore.id.asc()).all()
        scores_map = {}
        for sc in scores:
            if sc.submission_id in mongo_breakdowns_map:
                sc._mongo_breakdown = mongo_breakdowns_map[sc.submission_id]
            scores_map[sc.submission_id] = sc

        for s in submissions:
            s._preloaded_profiles = profiles_map.get(s.id, [])
            s._latest_score_cache = scores_map.get(s.id)
            if s.id in mongo_responses_map:
                s._mongo_responses_cache = mongo_responses_map[s.id]
        return submissions

    @property
    def latest_score(self):
        if hasattr(self, '_latest_score_cache') and self._latest_score_cache is not None:
            return self._latest_score_cache

        from sqlalchemy import inspect
        insp = inspect(self)
        if 'calculated_scores' not in insp.unloaded:
            scores = list(self.calculated_scores)
            if scores:
                scores.sort(key=lambda s: s.id, reverse=True)
                self._latest_score_cache = scores[0]
                return scores[0]
            return None

        score = self.calculated_scores.order_by(db.desc('id')).first()
        self._latest_score_cache = score
        return score

    def _get_mongo_response_doc(self):
        if hasattr(self, '_mongo_responses_cache') and self._mongo_responses_cache is not None:
            return self._mongo_responses_cache
        doc = DynamicDocumentRepository.get_submission_responses(self.id)
        if doc is not None:
            self._mongo_responses_cache = doc
        return doc

    def get_dynamic_answers(self) -> dict:
        """Return {field_key: answer_value} from MongoDB submission_responses."""
        doc = self._get_mongo_response_doc()
        if doc and isinstance(doc.get('answers'), dict):
            return dict(doc['answers'])
        return {}

    def get_response_items(self) -> list:
        """Return standardized dynamic response items from MongoDB field_snapshots."""
        doc = self._get_mongo_response_doc()
        if not doc or not isinstance(doc.get('field_snapshots'), list):
            return []
        return [
            {
                'field_id': snap.get('field_id'),
                'field_key': snap.get('field_key'),
                'label': snap.get('label') or snap.get('field_key') or 'Field',
                'field_type': snap.get('field_type') or 'text',
                'platform_metric_binding': snap.get('platform_metric_binding'),
                'value_text': snap.get('value_text'),
                'file_path': snap.get('file_path'),
            }
            for snap in doc['field_snapshots']
        ]

    def get_value(self, field_key):
        return self.get_dynamic_answers().get(field_key)

    def to_dict(self, include_values=False, include_scores=True):
        data = {
            'id': self.id,
            'uuid': self.uuid,
            'form_id': self.form_id,
            'student_name': self.student_name,
            'roll_number': self.roll_number,
            'email': self.email,
            'phone': self.phone,
            'department': self.department,
            'semester': self.semester,
            'batch': self.batch,
            'cgpa': self.cgpa,
            'backlogs': self.backlogs,
            'status': self.status,
            'verification_status': self.verification_status,
            'teacher_remarks': self.teacher_remarks,
            'manual_score_adjustment': self.manual_score_adjustment,
            'error_message': self.error_message,
            'submitted_at': self.submitted_at.isoformat() if self.submitted_at else None
        }
        if include_scores and self.latest_score:
            data['score'] = self.latest_score.to_dict()
        if include_values:
            data['values'] = self.get_response_items()
            data['profiles'] = [p.to_dict() for p in self.platform_profiles_list]
        return data

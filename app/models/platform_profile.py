from datetime import datetime, timezone
from app.models import db


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class PlatformProfile(db.Model):
    """Fixed-schema normalized coding platform summary stored in Neon PostgreSQL.
    Variable-schema raw JSON payloads per platform are stored in MongoDB (platform_profile_payloads).
    """
    __tablename__ = 'platform_profiles'

    id = db.Column(db.Integer, primary_key=True)
    submission_id = db.Column(db.Integer, db.ForeignKey('submissions.id'), nullable=False, index=True)
    platform_name = db.Column(db.String(50), nullable=False, index=True)
    username = db.Column(db.String(100), nullable=False)
    profile_url = db.Column(db.String(300), nullable=True)
    avatar_url = db.Column(db.String(300), nullable=True)

    # Normalized numeric summary fields for fast relational queries
    problems_solved = db.Column(db.Integer, default=0)
    contest_rating = db.Column(db.Float, default=0.0)
    highest_rating = db.Column(db.Float, default=0.0)
    global_rank = db.Column(db.Integer, default=0)
    stars_or_badges = db.Column(db.Integer, default=0)
    score = db.Column(db.Float, default=0.0)

    extraction_status = db.Column(db.String(30), default='success')
    error_message = db.Column(db.String(300), nullable=True)
    extracted_at = db.Column(db.DateTime, default=utc_now)

    @property
    def effective_raw_data(self) -> dict:
        """Return dynamic raw platform payload from MongoDB."""
        if hasattr(self, '_mongo_raw_data') and self._mongo_raw_data is not None:
            return self._mongo_raw_data
        from app.storage import DynamicDocumentRepository
        if self.submission_id:
            payloads = DynamicDocumentRepository.get_platform_payloads(self.submission_id)
            p_key = (self.platform_name or '').lower()
            self._mongo_raw_data = payloads.get(p_key, {})
            return self._mongo_raw_data
        return {}

    def to_dict(self):
        return {
            'id': self.id,
            'submission_id': self.submission_id,
            'platform': self.platform_name,
            'username': self.username,
            'profile_url': self.profile_url,
            'avatar_url': self.avatar_url,
            'problems_solved': self.problems_solved,
            'contest_rating': self.contest_rating,
            'highest_rating': self.highest_rating,
            'global_rank': self.global_rank,
            'stars_or_badges': self.stars_or_badges,
            'score': self.score,
            'extraction_status': self.extraction_status,
            'raw_data': self.effective_raw_data,
            'extracted_at': self.extracted_at.isoformat() if self.extracted_at else None
        }

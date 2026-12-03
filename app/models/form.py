import uuid
from dataclasses import dataclass, field as dc_field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from app.models import db
from app.storage import DynamicDocumentRepository


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass
class DynamicFieldOption:
    """In-memory representation of a dynamic dropdown option stored inside MongoDB form_schemas."""
    label: str
    value: str
    display_order: int = 0
    id: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            'id': self.id,
            'label': self.label,
            'value': self.value,
            'display_order': self.display_order,
        }


@dataclass
class DynamicFieldSchema:
    """In-memory representation of a dynamic form field stored in MongoDB form_schemas."""
    field_key: str
    label: str
    field_type: str = 'text'
    id: Optional[int] = None
    form_id: Optional[int] = None
    placeholder: str = ''
    help_text: str = ''
    is_required: bool = False
    default_value: str = ''
    section_title: str = 'General Details'
    display_order: int = 0
    platform_metric_binding: Optional[str] = None
    validation_rules: Dict[str, Any] = dc_field(default_factory=dict)
    conditional_rules: Dict[str, Any] = dc_field(default_factory=dict)
    options: List[DynamicFieldOption] = dc_field(default_factory=list)

    @property
    def options_list(self) -> List[DynamicFieldOption]:
        return self.options

    @classmethod
    def from_dict(cls, raw: Dict[str, Any], form_id: Optional[int] = None, idx: int = 0) -> 'DynamicFieldSchema':
        raw_opts = raw.get('options') or []
        parsed_opts: List[DynamicFieldOption] = []
        for opt_idx, opt in enumerate(raw_opts):
            if isinstance(opt, dict):
                lbl = str(opt.get('label', '')).strip()
                val = str(opt.get('value', lbl)).strip()
                opt_id = opt.get('id')
                order = int(opt.get('display_order', opt_idx) or opt_idx)
            else:
                lbl = str(opt).strip()
                val = lbl
                opt_id = None
                order = opt_idx
            if lbl:
                parsed_opts.append(DynamicFieldOption(id=opt_id, label=lbl, value=val, display_order=order))

        return cls(
            id=raw.get('id') if raw.get('id') is not None else (idx + 1),
            form_id=raw.get('form_id') or form_id,
            field_key=str(raw.get('field_key') or f'field_{idx + 1}'),
            label=str(raw.get('label') or 'Untitled Field'),
            field_type=str(raw.get('field_type') or 'text'),
            placeholder=str(raw.get('placeholder') or ''),
            help_text=str(raw.get('help_text') or ''),
            is_required=bool(raw.get('is_required', False)),
            default_value=str(raw.get('default_value') or ''),
            section_title=str(raw.get('section_title') or 'General Details'),
            display_order=int(raw.get('display_order', idx + 1) or (idx + 1)),
            platform_metric_binding=raw.get('platform_metric_binding') or None,
            validation_rules=raw.get('validation_rules') or {},
            conditional_rules=raw.get('conditional_rules') or {},
            options=parsed_opts,
        )

    def to_dict(self, include_options: bool = True) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            'id': self.id,
            'form_id': self.form_id,
            'field_key': self.field_key,
            'label': self.label,
            'field_type': self.field_type,
            'placeholder': self.placeholder,
            'help_text': self.help_text,
            'is_required': self.is_required,
            'default_value': self.default_value,
            'section_title': self.section_title,
            'display_order': self.display_order,
            'platform_metric_binding': self.platform_metric_binding,
            'validation_rules': self.validation_rules or {},
            'conditional_rules': self.conditional_rules or {},
        }
        if include_options:
            data['options'] = [opt.to_dict() for opt in self.options]
        return data


class Form(db.Model):
    """Fixed-schema assessment form metadata stored in Neon PostgreSQL.
    Dynamic per-form field schemas are stored in MongoDB (form_schemas).
    """
    __tablename__ = 'forms'

    id = db.Column(db.Integer, primary_key=True)
    uuid = db.Column(db.String(36), unique=True, nullable=False, default=lambda: str(uuid.uuid4()), index=True)
    slug = db.Column(db.String(80), unique=True, nullable=False, index=True)
    title = db.Column(db.String(250), nullable=False)
    description = db.Column(db.Text, nullable=True)
    instructions = db.Column(db.Text, nullable=True)
    college_logo = db.Column(db.String(300), nullable=True)
    theme_color = db.Column(db.String(20), default='#4f46e5')

    teacher_id = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=False, index=True)

    # Publishing & access control
    is_published = db.Column(db.Boolean, default=False)
    is_closed = db.Column(db.Boolean, default=False)
    deadline = db.Column(db.DateTime, nullable=True)
    max_responses = db.Column(db.Integer, nullable=True)
    allow_edit = db.Column(db.Boolean, default=False)
    one_per_roll = db.Column(db.Boolean, default=True)
    one_per_email = db.Column(db.Boolean, default=True)
    one_per_phone = db.Column(db.Boolean, default=False)
    enable_leaderboard = db.Column(db.Boolean, default=True)
    is_public = db.Column(db.Boolean, default=True)
    qr_code_path = db.Column(db.String(300), nullable=True)

    created_at = db.Column(db.DateTime, default=utc_now)
    updated_at = db.Column(db.DateTime, default=utc_now, onupdate=utc_now)

    # Fixed relational relationships
    submissions = db.relationship('Submission', backref='form', lazy='dynamic', cascade='all, delete-orphan')
    formulas = db.relationship('ScoreFormula', backref='form', lazy='dynamic', cascade='all, delete-orphan')
    leaderboard_entries = db.relationship('LeaderboardEntry', backref='parent_form', lazy='dynamic', cascade='all, delete-orphan')

    @property
    def submission_count(self):
        if hasattr(self, '_submission_count_cache') and self._submission_count_cache is not None:
            return self._submission_count_cache
        return self.submissions.count()

    @property
    def is_open(self):
        if not self.is_published or self.is_closed:
            return False
        if self.deadline and utc_now() > self.deadline:
            return False
        if self.max_responses and self.submission_count >= self.max_responses:
            return False
        return True

    def get_fields_payload(self) -> List[Dict[str, Any]]:
        """Return ordered dynamic field definitions from MongoDB."""
        if hasattr(self, '_mongo_fields_cache') and self._mongo_fields_cache is not None:
            return self._mongo_fields_cache
        raw_fields = DynamicDocumentRepository.get_form_schema(self.id) or []
        ordered = sorted(raw_fields, key=lambda f: int(f.get('display_order', 0) or 0))
        self._mongo_fields_cache = ordered
        return ordered

    def get_fields(self) -> List[DynamicFieldSchema]:
        """Return ordered DynamicFieldSchema objects from MongoDB."""
        payload = self.get_fields_payload()
        return [DynamicFieldSchema.from_dict(item, form_id=self.id, idx=idx) for idx, item in enumerate(payload)]

    def save_fields(self, fields_payload: List[Dict[str, Any]]) -> bool:
        """Persist dynamic field schema to MongoDB and refresh local cache."""
        self._mongo_fields_cache = fields_payload
        return DynamicDocumentRepository.save_form_schema(self.id, self.uuid, fields_payload)

    def to_dict(self, include_fields=False):
        data = {
            'id': self.id,
            'uuid': self.uuid,
            'slug': self.slug,
            'title': self.title,
            'description': self.description,
            'instructions': self.instructions,
            'theme_color': self.theme_color,
            'is_published': self.is_published,
            'is_closed': self.is_closed,
            'is_open': self.is_open,
            'deadline': self.deadline.isoformat() if self.deadline else None,
            'max_responses': self.max_responses,
            'submission_count': self.submission_count,
            'enable_leaderboard': self.enable_leaderboard,
            'is_public': self.is_public,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'teacher': {
                'id': self.teacher.id,
                'name': self.teacher.full_name,
                'college': self.teacher.college_name,
                'department': self.teacher.department
            } if self.teacher else None
        }
        if include_fields:
            data['fields'] = [f.to_dict(include_options=True) for f in self.get_fields()]
        return data

import re
from flask import Blueprint, jsonify, request, abort, current_app
from flask_login import login_required, current_user
from app.models import db
from app.models.form import Form, DynamicFieldSchema
from app.models.submission import Submission
from app.models.scoring import LeaderboardEntry
from app.extractors import extract_all_profiles
from app.scoring_engine.formula_evaluator import FormulaEvaluator
from app.storage import DynamicDocumentRepository

api_bp = Blueprint('api', __name__, url_prefix='/api')

@api_bp.route('/form/<int:form_id>/fields', methods=['GET'])
@login_required
def get_form_fields(form_id):
    form = Form.query.filter_by(id=form_id, teacher_id=current_user.id).first_or_404()
    fields_payload = [f.to_dict(include_options=True) for f in form.get_fields()]
    return jsonify({
        'status': 'success',
        'form': form.to_dict(),
        'fields': fields_payload
    })

@api_bp.route('/form/<int:form_id>/save-fields', methods=['POST'])
@login_required
def save_form_fields(form_id):
    form = Form.query.filter_by(id=form_id, teacher_id=current_user.id).first_or_404()
    data = request.get_json()
    if not data or 'fields' not in data:
        return jsonify({'status': 'error', 'message': 'Invalid payload: fields array required'}), 400

    fields_data = data['fields']
    if not isinstance(fields_data, list):
        return jsonify({'status': 'error', 'message': 'Fields must be a list'}), 400

    try:
        seen_keys = set()
        serialized_fields = []

        for order_idx, f_data in enumerate(fields_data):
            raw_key = (f_data.get('field_key') or f_data.get('label') or f"field_{order_idx + 1}").strip()
            clean_key = re.sub(r'[^a-zA-Z0-9_]', '_', raw_key).strip('_') or f"field_{order_idx + 1}"
            unique_key = clean_key
            suffix = 1
            while unique_key in seen_keys:
                suffix += 1
                unique_key = f"{clean_key}_{suffix}"
            seen_keys.add(unique_key)

            raw_options = f_data.get('options') or []
            normalized_options = []
            for opt_idx, opt in enumerate(raw_options):
                if isinstance(opt, dict):
                    lbl = str(opt.get('label', '')).strip()
                    val = str(opt.get('value', lbl)).strip()
                    opt_id = opt.get('id') or (opt_idx + 1)
                else:
                    lbl = str(opt).strip()
                    val = lbl
                    opt_id = opt_idx + 1
                if lbl:
                    normalized_options.append({
                        'id': opt_id,
                        'label': lbl,
                        'value': val,
                        'display_order': opt_idx,
                    })

            field_id = f_data.get('id')
            try:
                field_id = int(field_id) if field_id is not None else (order_idx + 1)
            except (ValueError, TypeError):
                field_id = order_idx + 1

            field_schema = DynamicFieldSchema.from_dict({
                'id': field_id,
                'form_id': form.id,
                'field_key': unique_key,
                'label': f_data.get('label', 'Untitled Field'),
                'field_type': f_data.get('field_type', 'text'),
                'placeholder': f_data.get('placeholder', ''),
                'help_text': f_data.get('help_text', ''),
                'is_required': bool(f_data.get('is_required', False)),
                'default_value': f_data.get('default_value', ''),
                'section_title': f_data.get('section_title', 'General'),
                'display_order': order_idx + 1,
                'platform_metric_binding': f_data.get('platform_metric_binding') or None,
                'validation_rules': f_data.get('validation_rules') or {},
                'conditional_rules': f_data.get('conditional_rules') or {},
                'options': normalized_options,
            }, form_id=form.id, idx=order_idx)
            serialized_fields.append(field_schema.to_dict(include_options=True))

        if not form.save_fields(serialized_fields):
            return jsonify({'status': 'error', 'message': 'Failed to save dynamic form schema to MongoDB'}), 500

        return jsonify({
            'status': 'success',
            'message': 'Form fields successfully saved!',
            'fields': serialized_fields
        })

    except Exception as e:
        current_app.logger.exception("Error saving form fields: %s", e)
        return jsonify({
            'status': 'error',
            'message': f"Failed to save form fields: {str(e)}"
        }), 500

@api_bp.route('/submission/<uuid>/status', methods=['GET'])
def get_submission_status(uuid):
    submission = Submission.query.filter_by(uuid=uuid).first_or_404()
    Submission.preload_for_list([submission])
    score = submission.latest_score
    profiles = [p.to_dict() for p in submission.platform_profiles_list]
    
    return jsonify({
        'status': submission.status,
        'student_name': submission.student_name,
        'roll_number': submission.roll_number,
        'cgpa': submission.cgpa,
        'backlogs': submission.backlogs,
        'score': score.to_dict() if score else None,
        'profiles': profiles,
        'error': submission.error_message
    })

@api_bp.route('/profile/test-extract', methods=['POST'])
@login_required
def test_extract_profile():
    """Allows teachers to preview statistics for any handle or profile URL."""
    data = request.get_json() or {}
    platform = data.get('platform', 'leetcode').lower()
    handle = data.get('handle', '').strip()
    
    if not handle:
        return jsonify({'status': 'error', 'message': 'Handle or URL is required'}), 400
        
    stats = extract_all_profiles({platform: handle})
    return jsonify({
        'status': 'success',
        'platform': platform,
        'handle': handle,
        'data': stats.to_dict().get(platform)
    })

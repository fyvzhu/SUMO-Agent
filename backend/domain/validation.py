"""Business validation facts shared by tools, file parsers and recovery."""
from pydantic import ValidationError


class InputError(ValueError):
    def __init__(self, category, code, fields, message, *, evidence=None, action=None):
        super().__init__(message)
        file_issue = category in {'E08', 'E09', 'E10'}
        self.issue = dict(
            issue='file_role_mismatch' if category == 'E08' else
                  'invalid_file' if file_issue else 'invalid_parameters',
            category=category, detail_code=code, affected_fields=list(fields),
            evidence=evidence or {}, recommended_action=action or (
                'rebind_resource' if file_issue else 'clarify_user'))


def combination(code, fields, message):
    return InputError('E07', code, fields, message)


_RANGE = {'greater_than', 'greater_than_equal', 'less_than', 'less_than_equal', 'multiple_of'}


def validation_issue(error):
    """Preserve trusted error codes and field locations, never raw inputs or exceptions."""
    if not isinstance(error, ValidationError):
        return getattr(error, 'issue', None)
    details = []
    fields = set()
    for e in error.errors(include_input=False, include_url=False):
        loc = e['loc']
        specific = getattr(e.get('ctx', {}).get('error'), 'issue', {})
        affected = specific.get('affected_fields', [str(loc[0])] if loc else [])
        fields.update(affected)
        category = specific.get('category')
        if not category:
            category = 'E05' if e['type'] in _RANGE else (
                'E07' if not loc and e['type']=='value_error' else 'E04')
        details.append(dict(category=category, detail_code=specific.get('detail_code', e['type']),
                            location=list(loc), fields=affected))
    first = details[0]
    return dict(issue='invalid_parameters', category=first['category'], detail_code=first['detail_code'],
                affected_fields=sorted(fields), evidence={'errors':details[:8]},
                recommended_action='repair_parameters')

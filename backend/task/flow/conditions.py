"""Small expression interpreter for trusted YAML conditions, without eval."""
import ast
import operator

_COMPARISONS = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Is: operator.is_,
    ast.IsNot: operator.is_not, ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge, ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}


def parse_condition(source):
    if not isinstance(source, str) or len(source) > 2048:
        raise ValueError('Invalid condition')
    tree = ast.parse(source, mode='eval')
    if sum(1 for _ in ast.walk(tree)) > 128:
        raise ValueError('Condition too complex')

    def check(node):
        if isinstance(node, ast.Constant):
            return
        if isinstance(node, (ast.List, ast.Tuple)):
            for item in node.elts:
                check(item)
            return
        if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
            for item in node.values:
                check(item)
            return
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            check(node.operand)
            return
        if isinstance(node, ast.Compare) and all(type(op) in _COMPARISONS for op in node.ops):
            for item in [node.left, *node.comparators]:
                check(item)
            return
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in {'slots', 'context'} and node.func.attr == 'get'
                and not node.keywords and 1 <= len(node.args) <= 2
                and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            for arg in node.args:
                check(arg)
            return
        raise ValueError('Only slots/context.get, constants and boolean comparisons are allowed')

    check(tree.body)
    return tree.body


def evaluate_condition(source, *, slots, context):
    root = parse_condition(source)

    def visit(node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, (ast.List, ast.Tuple)):
            return [visit(item) for item in node.elts]
        if isinstance(node, ast.Call):
            mapping = slots if node.func.value.id == 'slots' else context
            return mapping.get(*[visit(arg) for arg in node.args])
        if isinstance(node, ast.UnaryOp):
            return not visit(node.operand)
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                return all(visit(item) for item in node.values)
            return any(visit(item) for item in node.values)
        left = visit(node.left)
        for op, right_node in zip(node.ops, node.comparators):
            right = visit(right_node)
            if not _COMPARISONS[type(op)](left, right):
                return False
            left = right
        return True

    return bool(visit(root))

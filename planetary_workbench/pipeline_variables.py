"""受限的流程变量。只替换参数和成果名，条件不接受脚本、命令或环境变量。"""
import json
import operator
from pathlib import Path
import re

from .domain import ValidationError


_NAME = r"[A-Z][A-Z0-9_]{0,63}"
_BUILTINS = {"INDEX", "STEM", "FILENAME"}
_VARIABLE = re.compile(r"\$\{([^{}]{1,128})\}")
_TOKEN = re.compile(rf" *({_NAME}|[0-9]+|//|[()+*%\-])")
_WHEN = re.compile(rf'({_NAME}) *(==|!=|<=|>=|<|>) *({_NAME}|[+\-]?[0-9]+|"(?:[^"\\]|\\.)*")')
_MATH = {"+":operator.add, "-":operator.sub, "*":operator.mul, "//":operator.floordiv, "%":operator.mod}
_COMPARE = {"==":operator.eq, "!=":operator.ne, "<":operator.lt, ">":operator.gt,
            "<=":operator.le, ">=":operator.ge}


def recipe_keys(recipe):
    return {"title", "steps"} <= recipe.keys() <= {"title", "steps", "variables", "cases"}


def step_keys(step):
    return {"name", "params", "bindings"} <= step.keys() <= {"name", "params", "bindings", "when"}


def output_template(value):
    """允许表达式里的 // 整除，文件名本身仍然禁止目录。"""
    name = _VARIABLE.sub("value", value)
    return "/" not in name and "\\" not in name


def _check(ok, message):
    if not ok:
        raise ValidationError(message)


def _number(value):
    _check(re.fullmatch(r"[+\-]?[0-9]{1,19}", str(value)), "计算或数值比较需要十进制整数")
    result = int(value)
    _check(-(2**63) <= result < 2**63, "整数超出 64 位范围")
    return result


def _get(values, name):
    if name not in values:
        raise ValidationError(f"未定义变量 {name}，请核对全局值、逐景设置和逐景输入方式")
    return values[name]


def _expression(text, values):
    """普通变量保留原样。四则计算只用有界整数，静态检查时 None 代表尚未绑定。"""
    text = text.strip()
    if re.fullmatch(_NAME, text):
        return _get(values, text)
    tokens, start = [], 0
    while start < len(text):
        match = _TOKEN.match(text, start)
        _check(match and len(tokens) < 64, "变量表达式只支持整数、变量名、括号及 + - * // %")
        tokens.append(match[1])
        start = match.end()
    tokens.reverse()

    def parse(rank=0):
        _check(tokens, "变量表达式缺少操作数")
        token = tokens.pop()
        if token == "(":
            value = parse()
            _check(tokens and tokens.pop() == ")", "变量表达式括号不匹配")
        elif token in ("+", "-"):
            value = parse(3)
            if token == "-" and value is not None:
                value = _number(-value)
        elif token.isdigit():
            value = _number(token)
        else:
            value = _get(values, token)
            if value is not None:
                value = _number(value)
        while tokens and tokens[-1] in _MATH:
            op = tokens[-1]
            precedence = 1 if op in ("+", "-") else 2
            if precedence < rank:
                break
            tokens.pop()
            right = parse(precedence+1)
            _check(op not in ("//", "%") or right != 0, "变量表达式的除数不能为零")
            value = None if value is None or right is None else _number(_MATH[op](value, right))
        return value

    result = parse()
    _check(not tokens, "变量表达式格式无效，请核对括号和运算符")
    return None if result is None else str(result)


def expand(text, values):
    if not isinstance(text, str) or "${" not in text:
        return text
    result, size, start = [], 0, 0
    for match in _VARIABLE.finditer(text):
        raw = text[start:match.start()]
        _check("${" not in raw, "请核对变量占位符，格式为 ${NAME}，表达式最多 128 字符")
        value = _expression(match[1], values)
        replacement = match[0] if value is None else value
        size += len(raw) + len(replacement)
        _check(size <= 4096, "变量展开后参数超过 4096 字符")
        result.extend((raw, replacement))
        start = match.end()
    _check("${" not in text[start:], "请核对变量占位符，格式为 ${NAME}，表达式最多 128 字符")
    _check(size + len(text[start:]) <= 4096, "变量展开后参数超过 4096 字符")
    return "".join(result) + text[start:]


def enabled(step, values):
    if "when" not in step:
        return True
    when = step["when"]
    match = isinstance(when, str) and len(when) <= 256 and _WHEN.fullmatch(when.strip())
    _check(match, '请使用单个条件，例如 MODE == "crop" 或 INDEX >= 2')
    key, op, other = match.groups()
    left = _get(values, key)
    if other.startswith('"'):
        _check(op in ("==", "!="), "文本条件只支持 == 或 !=")
        try:
            right = json.loads(other)
        except ValueError as exc:
            raise ValidationError("请核对条件中的引号和转义字符") from exc
    else:
        literal = not re.fullmatch(_NAME, other)
        right = other if literal else _get(values, other)
        if literal or op not in ("==", "!="):
            left = None if left is None else _number(left)
            right = None if right is None else _number(right)
    return None if left is None or right is None else _COMPARE[op](left, right)


def _variables(values):
    _check(isinstance(values, dict), "variables 和每个逐景设置应为变量名与字符串组成的对象")
    for name, value in values.items():
        _check(isinstance(name, str) and re.fullmatch(_NAME, name) and name not in _BUILTINS,
               "变量名请以大写英文字母开头，仅含大写字母、数字及下划线，不能覆盖 INDEX、STEM、FILENAME")
        _check(isinstance(value, str) and len(value) <= 4096 and value.isprintable() and "${" not in value,
               f"{name} 请填写不超过 4096 字符的字符串，不支持嵌套变量")
    return values


class Variables:
    """按原始输入序号展开，选步或跳过某一分支不能改变后续各景编号。"""
    def __init__(self, recipe):
        self.common = _variables(recipe.get("variables", {}))
        self.cases = recipe.get("cases", {})
        _check(isinstance(self.cases, dict), "cases 应为按文件全名填写的逐景设置")
        self.sample = dict(self.common)
        for name, overrides in self.cases.items():
            _check(isinstance(name, str) and name.strip() and name.isprintable() and name not in (".", "..")
                   and "/" not in name and "\\" not in name, "cases 的键应为含扩展名的输入文件名，不含目录")
            self.sample.update(dict.fromkeys(_variables(overrides)))
        self.sample.update(dict.fromkeys(_BUILTINS))
        self.scenes = set()

    def inspect(self, step, i):
        """可先在无输入时验证名称和语法。与具体影像相关的值留待正式预览逐个校验。"""
        bindings = step["bindings"]
        for b in bindings.values():
            if isinstance(b, dict) and (b.get("kind") == "each" or
                    (b.get("kind") in ("step", "run") and type(b.get("step")) is int and b["step"] in self.scenes)):
                self.scenes.add(i)
                break
        values = self.sample if i in self.scenes else self.common
        enabled(step, values)
        params = {k:expand(v, values) for k,v in step["params"].items()}
        links = {}
        for key, b in bindings.items():
            if isinstance(b, dict) and "output" in b:
                context = self.sample if b.get("kind") == "group" else values
                b = dict(b, output=expand(b["output"], context))
            links[key] = b
        return dict(step, params=params, bindings=links)

    def bind(self, names):
        if self.cases:
            _check(len(set(names)) == len(names), "输入有重名文件，无法区分逐景设置，请拆分输入或移除 cases")
        self.names = names

    def scene(self, batch):
        name = self.names[batch]
        return dict(self.common, **self.cases.get(name, {}), INDEX=str(batch+1), FILENAME=name, STEM=Path(name).stem)

    def context(self, batch, i):
        return self.scene(batch) if i in self.scenes else self.common

from dataclasses import dataclass
import re


_ERROR_TYPES = frozenset({
    'AssertionError', 'AttributeError', 'FileNotFoundError', 'ImportError',
    'IndexError', 'KeyError', 'MemoryError', 'ModuleNotFoundError', 'NameError',
    'OverflowError', 'PermissionError', 'RuntimeError', 'SyntaxError', 'TypeError',
    'UnboundLocalError', 'ValueError', 'ZeroDivisionError', 'OutputValidationError',
})
_IDENTIFIER = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,127}$')


@dataclass(frozen=True)
class ExecutionFailureSummary:
    """Allowlisted generated-script failure facts safe to send to a repair request."""

    error_type: str
    line: int | None
    name: str | None = None
    caller_line: int | None = None
    validation_issues: tuple[str, ...] = ()

    def __post_init__(self):
        if self.error_type not in _ERROR_TYPES:
            raise ValueError('计算错误类型不在允许的诊断集合中。')
        if self.line is not None and (type(self.line) is not int or not 1 <= self.line <= 10_000_000):
            raise ValueError('计算错误行号无效。')
        if (self.caller_line is not None
                and (type(self.caller_line) is not int or not 1 <= self.caller_line <= 10_000_000)):
            raise ValueError('计算错误调用行号无效。')
        if self.name is not None and (not isinstance(self.name, str) or not _IDENTIFIER.fullmatch(self.name)):
            raise ValueError('计算错误名称无效。')
        if (not isinstance(self.validation_issues, (tuple, list))
                or len(self.validation_issues) > 128
                or any(not isinstance(issue, str) or not issue or len(issue) > 512
                       or any(ord(character) < 32 or ord(character) == 127 for character in issue)
                       for issue in self.validation_issues)):
            raise ValueError('计算输出结构诊断无效。')
        if self.validation_issues and self.error_type != 'OutputValidationError':
            raise ValueError('只有输出校验失败可以携带结构诊断。')
        object.__setattr__(self, 'validation_issues', tuple(self.validation_issues))

    def to_dict(self) -> dict:
        value = {'error_type': self.error_type, 'line': self.line, 'name': self.name}
        if self.caller_line is not None:
            value['caller_line'] = self.caller_line
        if self.validation_issues:
            value['validation_issues'] = list(self.validation_issues)
        return value

    @classmethod
    def from_value(cls, value):
        required = {'error_type', 'line', 'name'}
        allowed = required | {'caller_line', 'validation_issues'}
        if (not isinstance(value, dict) or not required <= set(value)
                or not set(value) <= allowed):
            return None
        try:
            issues = value.get('validation_issues', ())
            if not isinstance(issues, (tuple, list)):
                return None
            return cls(value['error_type'], value['line'], value['name'],
                       value.get('caller_line'), tuple(issues))
        except (TypeError, ValueError):
            return None

    def display_text(self) -> str:
        if self.error_type == 'OutputValidationError':
            details = '；'.join(self.validation_issues[:4])
            if len(self.validation_issues) > 4:
                details += f'；另有 {len(self.validation_issues) - 4} 项'
            suffix = f'：{details}' if details else ''
            return f'声明的 CSV/PNG 输出未通过结构校验{suffix}。'
        location = f'generated.py 第 {self.line} 行' if self.line is not None else 'generated.py'
        if self.caller_line is not None:
            location += f'（调用位置：第 {self.caller_line} 行）'
        if self.name is not None and self.error_type in ('NameError', 'UnboundLocalError'):
            return f'{self.error_type}，{location}，未定义名称 {self.name}。'
        return f'{self.error_type}，{location}。'

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    vehicle_id: str = ""
    station_name: str = ""
    step_index: int | None = None
    load: int | None = None
    capacity: int | None = None
    severity: str = "ERROR"

    def format(self):
        parts = [f"[{self.code}]", self.message]
        if self.vehicle_id:
            parts.append(f"車輛={self.vehicle_id}")
        if self.station_name:
            parts.append(f"站點={self.station_name}")
        if self.step_index is not None:
            parts.append(f"step={self.step_index}")
        if self.load is not None:
            parts.append(f"load={self.load}")
        if self.capacity is not None:
            parts.append(f"capacity={self.capacity}")
        return " ".join(parts)


@dataclass
class ValidationResult:
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def ok(self):
        return not any(issue.severity == "ERROR" for issue in self.issues)

    def add(self, issue):
        self.issues.append(issue)

    def extend(self, other):
        if other:
            self.issues.extend(other.issues)
        return self

    def error(self, code, message, **kwargs):
        self.add(ValidationIssue(code=code, message=message, severity="ERROR", **kwargs))

    def warning(self, code, message, **kwargs):
        self.add(ValidationIssue(code=code, message=message, severity="WARNING", **kwargs))

    def summary(self):
        return "\n".join(issue.format() for issue in self.issues)


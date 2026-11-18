"""Data classes for the scan result."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

READY = "ready"
CHECK = "check"


@dataclass
class Reason:
    """One item that the user must confirm before the load."""

    code: str
    text: str


@dataclass
class Dataset:
    """A set of files that loads into one bronze table."""

    id: str
    folder: str
    rel_folder: str
    format: str
    family: str = ""
    glob: str | None = None
    sheet: str | None = None
    compression: str | None = None
    chips: list[str] = field(default_factory=list)
    options: dict[str, str] = field(default_factory=dict)
    columns: list[str] = field(default_factory=list)
    sample_rows: list[list[str]] = field(default_factory=list)
    file_count: int = 0
    total_size: int = 0
    partitioned: bool = False
    table: str = ""
    reasons: list[Reason] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    table_properties: dict[str, str] = field(default_factory=dict)
    leading_zero_columns: list[str] = field(default_factory=list)
    date_columns: list[str] = field(default_factory=list)
    date_format: str | None = None
    encoding: str = "UTF-8"
    header_certain: bool = True
    sample_file: str | None = None

    @property
    def state(self) -> str:
        return CHECK if self.reasons else READY

    def to_dict(self, with_samples: bool = True) -> dict:
        data = asdict(self)
        data["state"] = self.state
        if not with_samples:
            data.pop("sample_rows")
        return data


@dataclass
class InventoryItem:
    """Files that the app lists but does not load."""

    folder: str
    rel_folder: str
    kind: str
    chip: str
    message: str
    severity: str  # "block" (not supported) or "skip" (skipped)
    file_count: int = 0
    total_size: int = 0
    example: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ScanResult:
    """The result of one scan of a landing folder."""

    root: str
    file_count: int = 0
    total_size: int = 0
    seconds: float = 0.0
    datasets: list[Dataset] = field(default_factory=list)
    inventory: list[InventoryItem] = field(default_factory=list)
    too_large: bool = False
    stop_message: str = ""
    folders: list[str] = field(default_factory=list)
    # Files that the app does not load (relative paths), so Monitor can find files that arrive later.
    unread: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        ready = sum(1 for d in self.datasets if d.state == READY)
        return {
            "ready": ready,
            "check": len(self.datasets) - ready,
            "not_processed": len(self.inventory),
        }

    def to_dict(self, with_samples: bool = True) -> dict:
        return {
            "root": self.root,
            "file_count": self.file_count,
            "total_size": self.total_size,
            "seconds": round(self.seconds, 1),
            "too_large": self.too_large,
            "stop_message": self.stop_message,
            "counts": self.counts(),
            "datasets": [d.to_dict(with_samples) for d in self.datasets],
            "inventory": [i.to_dict() for i in self.inventory],
            "folders": self.folders,
        }

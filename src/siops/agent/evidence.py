"""Local content-addressed artifacts for actual telemetry queries."""

import json
import os
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import cast

from pydantic import BaseModel

from siops.telemetry import Signal

_ARTIFACT_ID = re.compile(r"[a-f0-9]{64}")


@dataclass(frozen=True)
class EvidenceRef:
    artifact_id: str


class EvidenceStore:
    def __init__(self, directory: Path, *, create: bool = True) -> None:
        self._directory = directory.resolve()
        if create:
            self._directory.mkdir(parents=True, exist_ok=True)

    def save(
        self, *, incident_id: str, signal: Signal, request: BaseModel, result: BaseModel
    ) -> EvidenceRef:
        """Record the query and response without adding evaluator metadata."""
        payload = json.dumps(
            {
                "schema_version": "0.1",
                "incident_id": incident_id,
                "signal": signal.value,
                "query": request.model_dump(mode="json"),
                "response": result.model_dump(mode="json"),
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        ref = EvidenceRef(sha256(payload).hexdigest())
        path = self._path(ref)
        with NamedTemporaryFile(
            dir=self._directory, prefix=".evidence-", delete=False
        ) as handle:
            temporary = Path(handle.name)
            try:
                handle.write(payload)
                handle.close()
                os.link(temporary, path)
            except FileExistsError:
                self.load(ref)
            finally:
                temporary.unlink()
        return ref

    def load(self, ref: EvidenceRef) -> dict[str, object]:
        path = self._path(ref)
        if path.is_symlink():
            raise ValueError("evidence artifact must be a local file")
        payload = path.read_bytes()
        if sha256(payload).hexdigest() != ref.artifact_id:
            raise ValueError("evidence artifact checksum mismatch")
        return cast(dict[str, object], json.loads(payload))

    def _path(self, ref: EvidenceRef) -> Path:
        if _ARTIFACT_ID.fullmatch(ref.artifact_id) is None:
            raise ValueError("invalid evidence artifact ID")
        return self._directory / f"{ref.artifact_id}.json"

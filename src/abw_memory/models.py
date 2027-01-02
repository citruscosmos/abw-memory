"""Front matter schemas for records and ledger entities."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

RecordType = Literal["event", "decision", "preference", "fact", "lesson", "reference", "source"]
Origin = Literal["user_stated", "agent_observed", "agent_inferred", "external", "imported", "derived"]
Trust = Literal["verified", "unverified", "untrusted"]
Sensitivity = Literal["none", "personal", "restricted"]
SENSITIVITY_ORDER = ("none", "personal", "restricted")
EntityType = Literal["person", "org", "project", "system", "concept", "place", "thing"]

ENTITY_TYPES = ("person", "org", "project", "system", "concept", "place", "thing")
ENTITY_ID_RE = re.compile(r"^(person|org|project|system|concept|place|thing)/[a-z0-9][a-z0-9-]*$")
RECORD_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-[0-9a-f]{4,}$")
PIN_REPO_RE = re.compile(r"^[\w.-]+(/[\w.~+-]+)+$")  # no scheme, no user: a token in a URL cannot get in
# Absolute dates only: 2026, 2026-12, 2026-12-06, or an ISO date-time.
DATE_RE = re.compile(r"^\d{4}(-\d{2}(-\d{2}([T ]\d{2}:\d{2}(:\d{2})?(Z|[+-]\d{2}:?\d{2})?)?)?)?$")


def _check_date(v: str | None) -> str | None:
    if v is None or v == "":
        return None
    v = str(v)
    if not DATE_RE.match(v):
        raise ValueError(
            f"'{v}' is not an absolute date. Use YYYY, YYYY-MM, YYYY-MM-DD or an ISO date-time; "
            "relative words such as 'yesterday' are not accepted"
        )
    return v


class Mention(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    id: str | None = None
    candidates: list[str] = Field(default_factory=list)


class Pin(BaseModel):
    """A place in a repository that stays the same: the text of the record stood there, in that commit."""

    model_config = ConfigDict(extra="forbid")
    repo: str = Field(pattern=PIN_REPO_RE)  # host/owner/repo
    commit: str = Field(pattern=r"^[0-9a-f]{40,64}$")
    path: str = Field(min_length=1)  # from the top of the repository
    line: int | None = Field(default=None, ge=1)


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    type: RecordType
    summary: str = Field(min_length=1)
    occurred_at: str | None = None
    occurred_until: str | None = None
    recorded_at: str
    subject: str | None = None
    entities: list[str] = Field(default_factory=list)
    mentions: list[Mention] = Field(default_factory=list)
    supersedes: list[str] = Field(default_factory=list)
    related: list[str] = Field(default_factory=list)
    scope: str = Field(min_length=1)
    origin: Origin
    trust: Trust = "unverified"
    source: str | None = None
    pin: Pin | None = None
    author: str = Field(min_length=1)
    applies_to: str | None = None
    standing: Literal["once", "standing"] | None = None
    valid_until: str | None = None
    topics: list[str] = Field(default_factory=list)
    sensitivity: Sensitivity = "none"
    # Where this record came from inside its source, stable across re-imports (a Message-ID, a PR
    # number, a file section). Records with a key get an id computed from the key and the text.
    key: str | None = None

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not RECORD_ID_RE.match(v):
            raise ValueError(f"'{v}' is not a record id (YYYY-MM-DD-xxxx…)")
        return v

    @field_validator("occurred_at", "occurred_until", "valid_until", mode="before")
    @classmethod
    def _dates(cls, v):
        return _check_date(v)

    @field_validator("recorded_at", mode="before")
    @classmethod
    def _recorded(cls, v):
        return str(v)


class FormerName(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    until: str | None = None


class Affiliation(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    org: str
    role: str | None = None
    from_: str | None = Field(default=None, alias="from")
    until: str | None = None


class Distinct(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    reason: str | None = None
    date: str | None = None


class ScopedName(BaseModel):
    """A weak name that stands for this entity inside one scope (and the scopes below it)."""

    model_config = ConfigDict(extra="forbid")
    text: str
    scope: str


class Entity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    type: EntityType
    kind: Literal["instance", "class"] = "instance"
    name: str = Field(min_length=1)
    kana: str | None = None
    description: str | None = None
    aliases: list[str] = Field(default_factory=list)  # strong: decides the entity on its own
    short_names: list[str] = Field(default_factory=list)  # weak: only for collecting candidates
    scoped_names: list[ScopedName] = Field(default_factory=list)  # weak in general, decisive inside a scope
    former_names: list[FormerName] = Field(default_factory=list)
    identifiers: dict[str, list[str]] = Field(default_factory=dict)
    affiliations: list[Affiliation] = Field(default_factory=list)
    status: Literal["provisional", "confirmed"] = "provisional"
    created_from: str | None = None
    merged_into: str | None = None
    distinct_from: list[Distinct] = Field(default_factory=list)
    possibly_same: list[str] = Field(default_factory=list)
    instance_of: list[str] = Field(default_factory=list)
    broader: list[str] = Field(default_factory=list)
    part_of: list[str] = Field(default_factory=list)
    scope: str | None = None
    sensitivity: Sensitivity = "none"  # personal / restricted: kept out of views that do not allow it

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ENTITY_ID_RE.match(v):
            raise ValueError(f"'{v}' is not an entity id (<type>/<slug>, lower-case letters, digits, hyphens)")
        return v

    @field_validator("identifiers", mode="before")
    @classmethod
    def _identifiers(cls, v):
        out: dict[str, list[str]] = {}
        for k, vals in (v or {}).items():
            out[str(k)] = [str(x) for x in (vals if isinstance(vals, list) else [vals])]
        return out

    def model_post_init(self, _ctx) -> None:
        if not self.id.startswith(self.type + "/"):
            raise ValueError(f"id '{self.id}' does not start with its type '{self.type}/'")

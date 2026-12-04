"""Candidate profile: CV text + matching preferences.

Locally these come from the gitignored `profile/` folder. In CI they come from
the PROFILE_CV_TEXT and PROFILE_PREFS_YAML secrets, so the CV never lands in
the public repo.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import yaml

from jobtracker.config import Settings, get_settings


@dataclass
class RolePref:
    name: str
    weight: float
    keywords: list[str]


@dataclass
class LocationPref:
    name: str
    weight: float
    patterns: list[str]
    # If set, at least one of these must also appear (e.g. Remote must say APAC/Asia)
    requires: list[str] = field(default_factory=list)


@dataclass
class Preferences:
    roles: list[RolePref]
    locations: list[LocationPref]
    job_types: list[str] = field(
        default_factory=lambda: ["full_time", "internship", "part_time", "contract"]
    )
    exclude_title_keywords: list[str] = field(default_factory=list)
    exclude_title_any: list[str] = field(default_factory=list)
    remote_exclude_regions: list[str] = field(default_factory=list)
    min_score: float = 0.0
    seniority: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> Preferences:
        return cls(
            roles=[RolePref(**r) for r in d.get("roles", [])],
            locations=[LocationPref(**loc) for loc in d.get("locations", [])],
            job_types=d.get("job_types") or cls.__dataclass_fields__["job_types"].default_factory(),
            exclude_title_keywords=[k.lower() for k in d.get("exclude_title_keywords", [])],
            exclude_title_any=[k.lower() for k in d.get("exclude_title_any", [])],
            remote_exclude_regions=[k.lower() for k in d.get("remote_exclude_regions", [])],
            min_score=float(d.get("min_score", 0)),
            seniority=d.get("seniority"),
        )


@dataclass
class Profile:
    cv_text: str
    prefs: Preferences


def load_profile(settings: Settings | None = None) -> Profile:
    s = settings or get_settings()
    if s.profile_cv_text:
        cv = s.profile_cv_text
    elif s.profile_cv_path.exists():
        cv = s.profile_cv_path.read_text(encoding="utf-8")
    else:
        raise FileNotFoundError(f"No CV found: set PROFILE_CV_TEXT or create {s.profile_cv_path}")
    if s.profile_prefs_yaml:
        raw = yaml.safe_load(s.profile_prefs_yaml)
    elif s.profile_prefs_path.exists():
        raw = yaml.safe_load(s.profile_prefs_path.read_text(encoding="utf-8"))
    else:
        raise FileNotFoundError(
            f"No preferences: set PROFILE_PREFS_YAML or create {s.profile_prefs_path}"
        )
    return Profile(cv_text=cv, prefs=Preferences.from_dict(raw))


def load_companies(settings: Settings | None = None) -> dict:
    s = settings or get_settings()
    if not s.companies_path.exists():
        return {"greenhouse": [], "watchlist": [], "watchlist_boost": 1.0}
    data = yaml.safe_load(s.companies_path.read_text(encoding="utf-8")) or {}
    data.setdefault("greenhouse", [])
    data.setdefault("watchlist", [])
    data.setdefault("watchlist_boost", 1.0)
    return data

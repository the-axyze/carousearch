"""Price ranges per group of a tracker's listings. Pure: tracked listings and the current time come in, a report
goes out.
"""

from dataclasses import dataclass
from typing import Any

from carousearch.storage import ListingRow


@dataclass(frozen=True)
class TrackedListing:
    row: ListingRow
    facts: dict[str, Any] | None  # None: not read yet

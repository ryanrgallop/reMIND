"""Selfhost seam: where Maps geocoding and static-map renders go (selfhost, selfhost).

Upstream calls https://maps.googleapis.com with GOOGLE_MAPS_API_KEY from
``utils/conversations/location.py`` and ``utils/static_map.py``. Setting
``OMI_MAPS_BASE_URL`` points both at a Google-shaped local service instead
(``/maps/api/geocode/json``, ``/maps/api/staticmap``); the real key is then never
sent and none is needed. Unset, behaviour is exactly upstream's.
"""

import os
from typing import Optional

GOOGLE_MAPS_BASE_URL = 'https://maps.googleapis.com'
LOCAL_MAPS_KEY = 'local'


def local_maps_base_url() -> Optional[str]:
    base = (os.getenv('OMI_MAPS_BASE_URL') or '').strip().rstrip('/')
    return base or None


def maps_base_url() -> str:
    return local_maps_base_url() or GOOGLE_MAPS_BASE_URL


def maps_api_key() -> Optional[str]:
    """The key to send: a placeholder for a local service (never the real key), else upstream's env."""
    if local_maps_base_url():
        return LOCAL_MAPS_KEY
    return os.getenv('GOOGLE_MAPS_API_KEY')

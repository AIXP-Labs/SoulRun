"""Check the decoded historical fixture, rather than treating compressed bytes as text."""
import base64
import io
import json
import sys
import zipfile

from conftest import ROOT
from legacy_snapshot import ARCHIVE


def test_the_frozen_legacy_sources_contain_no_private_data():
    sys.path.insert(0, str(ROOT/'tools'))
    import check_dist
    raw = base64.b64decode(json.loads(ARCHIVE.read_text('utf-8'))['data'], validate=True)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        problems = check_dist._member_paths([(m.orig_filename, m.is_dir()) for m in members], "legacy fixture")
        problems += check_dist._local_material(archive.namelist(), "legacy fixture")
        assert problems == []
        for member in members:
            if not member.is_dir():
                check_dist._privacy(member.filename, archive.read(member), problems)
        assert problems == []

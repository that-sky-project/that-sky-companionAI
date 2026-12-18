"""The reviewed 421629 export is not a blanket exception for game assets."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release_scan_t177', ROOT/'tools/scan_release.py')
scanner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scanner)


class PropsReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='t177-release-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bundle = self.root/scanner.PROP_ROOT
        self.bundle.mkdir(parents=True)
        self.catalog = (ROOT/scanner.PROP_ROOT/'catalog.json').read_bytes()

    def findings(self):
        return {(row['file'], row['kind']) for row in scanner.inspect_tree(self.root)['findings']}

    def test_missing_shard_and_modified_marker_are_detected(self):
        (self.bundle/'catalog.json').write_bytes(self.catalog)
        (self.bundle/'generation.json').write_bytes(b'{}')
        findings = self.findings()
        self.assertIn((scanner.PROP_ROOT+'generation.json', 'bundled_generated_game_data'), findings)
        self.assertIn((scanner.PROP_ROOT+'all/runtime/TableXmas.json', 'missing_props_file'), findings)

    def test_tampered_shard_still_checked_for_geometry_and_private_paths(self):
        (self.bundle/'catalog.json').write_bytes(self.catalog)
        rel = scanner.PROP_ROOT+'all/runtime/TableXmas.json'
        path = self.root/rel
        path.parent.mkdir(parents=True)
        value = 'C:/'+'Us'+'ers/private-fixture'
        path.write_text(json.dumps({'positions': [1], 'triangles': [0], 'path': value}), encoding='utf-8')
        findings = self.findings()
        for kind in ('bundled_generated_game_data', 'embedded_mesh_arrays', 'developer_home_path'):
            self.assertIn((rel, kind), findings)

    def test_modified_catalog_and_other_versions_rejected(self):
        (self.bundle/'catalog.json').write_bytes(self.catalog+b' ')
        other = self.bundle.parent/'other'
        other.mkdir()
        (other/'catalog.json').write_bytes(self.catalog)
        findings = self.findings()
        self.assertIn((scanner.PROP_ROOT+'catalog.json', 'missing_or_unreviewed_props_catalog'), findings)
        self.assertIn(('app/assets/props/other/catalog.json', 'bundled_generated_game_data'), findings)


if __name__ == '__main__':
    unittest.main()

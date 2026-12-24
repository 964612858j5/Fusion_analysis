import numpy as np
import pytest
pytest.importorskip("block01.qt")
from block01.ui.step1_presegmentation.montage_supply import MontageSupply


class Provider:
    def __init__(self, value):
        self.value = value
    def read_region(self, channel, level, y0, y1, x0, x1):
        return np.full((y1-y0, x1-x0), self.value), (y0, x0)


def test_original_patch_selects_provider_for_subrectangle():
    from types import SimpleNamespace
    bbox = (0, 10, 10, 20)
    supply = MontageSupply(Provider(1), providers={bbox: Provider(2)})
    try:
        spec = SimpleNamespace(read_key=("x", bbox, 0), rect=(2, 4, 12, 14), channel="DAPI", level=0)
        supply._read_plane(spec, 0)
        np.testing.assert_array_equal(supply.plane(spec), np.full((2, 2), 2))
        supply.set_providers({bbox: Provider(3)})
        np.testing.assert_array_equal(supply.plane(spec), np.full((2, 2), 2))
    finally:
        supply.close()


def test_composed_patches_match_their_individual_supplies():
    from test_step1_montage_view import OVERLAY
    from block01.ui.step1_presegmentation.montage_supply import spec_hash
    Provider.level_downsample_yx = lambda self, level: (1, 1)
    boxes = [(0, 10, 0, 10), (0, 10, 10, 20)]
    a, b = Provider(50), Provider(200)
    multi = MontageSupply(a, 'key', providers={boxes[0]: a, boxes[1]: b})
    singles = [MontageSupply(a, 'key'), MontageSupply(b, 'key')]
    try:
        for box, single in zip(boxes, singles):
            req = {'bbox': box, 'level': 0, 'spec': OVERLAY, 'stride': 1,
                   'spec_hash': spec_hash(OVERLAY), 'gen': 0}
            np.testing.assert_array_equal(multi._compose(req)[0], single._compose(req)[0])
    finally:
        multi.close()
        for supply in singles:
            supply.close()

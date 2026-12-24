import numpy as np
import pytest

from block01.core import random_patches as rp
from block01.ui.step1_presegmentation import random_job

MASK = np.ones((100, 800), dtype=bool)


def domain(i, **kwargs):
    return dict(name=str(i), region=(0, 100, i * 100, (i + 1) * 100), **kwargs)


def draw(n, domains, **kwargs):
    return rp.generate_per_roi(n, 5, 5, mask=MASK, ds=1, domains=domains, **kwargs)


@pytest.mark.parametrize('n,k,expected', [(9, 3, [3, 3, 3]), (10, 3, [4, 3, 3]), (5, 7, [1] * 7)])
def test_shares(n, k, expected):
    result = draw(n, [domain(i) for i in range(k)])
    assert [sum(i * 100 <= p[2] < (i + 1) * 100 for p in result.patches) for i in range(k)] == expected
    assert result.requested == max(n, k)
    assert 'empty' not in result.record()


def test_redistribution_empty_and_all_full():
    ds = [domain(0, cores=[]), domain(1), domain(2)]
    result = draw(9, ds)
    assert len(result.patches) == 9 and result.empty == ['0']
    assert result.record()['empty'] == ['0']
    assert [sum(i * 100 <= p[2] < (i + 1) * 100 for p in result.patches) for i in (1, 2)] == [5, 4]
    result = draw(3, [domain(0, cores=[]), domain(1, cores=[])])
    assert result.shortfall == 3 and result.empty == ['0', '1']


def test_core_turn_after_redistribution_and_exclusion():
    cores = [[(100, 0), (150, 0), (150, 100), (100, 100)], [(150, 0), (200, 0), (200, 100), (150, 100)]]
    avoid = [[(101, 1), (115, 1), (115, 20), (101, 20)]]
    result = draw(3, [domain(0, cores=[]), domain(1, cores=cores, avoid=avoid)])
    assert len(result.patches) == 3
    assert [p[2] < 150 for p in result.patches] == [True, False, True]
    assert all(not rp._rect_meets_polygon(p, avoid[0]) for p in result.patches)


def test_concave_overlap_existing_and_determinism():
    poly = [(0, 0), (100, 0), (100, 100), (60, 100), (60, 40), (40, 40), (40, 100), (0, 100)]
    domains = [domain(0, polygon=poly), dict(name='overlap', region=(0, 100, 0, 100))]
    existing = [(10, 15, 10, 15)]
    a = draw(20, domains, existing=existing, seed=7)
    assert a.patches == draw(20, domains, existing=existing, seed=7).patches
    assert all(rp.rect_inside_polygon(p, poly) for p in a.patches[:10])
    for i, patch in enumerate(a.patches):
        assert not any(rp._overlap(patch, other) for other in existing + a.patches[:i])


def test_job_reads_once_and_legacy_paths(monkeypatch):
    class Loader:
        shape = (100, 800)
        filepath = ''
        calls = 0
        def read_region_lowres(self, *args, **kwargs):
            self.calls += 1
            return MASK
    loader = Loader()
    monkeypatch.setattr(random_job, 'slide_level_downsamples', lambda loader: [1])
    monkeypatch.setattr(rp, 'tissue_mask', lambda signal, ds: signal)
    request = dict(loader=loader, channel=0, count=2, height=5, width=5, region=(0, 100, 0, 100))
    assert random_job.run_generation(request)['generation'].patches == [(81, 86, 61, 66), (49, 54, 25, 30)]
    core = [[(0, 0), (100, 0), (100, 100), (0, 100)]]
    assert random_job.run_generation(dict(request, cores=core))['generation'].patches == [(81, 86, 61, 66), (49, 54, 25, 30)]
    before = loader.calls
    random_job.run_generation(dict(request, domains=[domain(0), domain(1)]))
    assert loader.calls == before + 1


def test_partial_full():
    domains = [domain(0), dict(name='small', region=(0, 5, 100, 105)), domain(2)]
    result = draw(9, domains)
    assert len(result.patches) == 9
    assert sum(100 <= p[2] < 105 for p in result.patches) == 1


def test_what_one_roi_has_no_room_for_is_shared_evenly():
    result = draw(10, [domain(0), domain(1), domain(2, cores=[])])
    assert [sum(i * 100 <= p[2] < (i + 1) * 100 for p in result.patches) for i in range(3)] == [5, 5, 0]

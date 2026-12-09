"""tagger/stage_clock.py: per-image stage means, shares that add up to the wall time, one line per window."""
from tagger.stage_clock import StageClock


class Fake:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_window_opens_at_the_first_stage_and_reports_every_n_images():
    clock, cpu, lines = Fake(), Fake(), []
    c = StageClock(2, log=lambda line, flush: lines.append(line), clock=clock, cpu=cpu)
    clock.t = 100.0  # model load: not in the window
    for _ in range(2):
        with c.stage("fetch"):
            clock.t += 0.1
        with c.stage("characters"):
            clock.t += 0.8; cpu.t += 0.8
        c.add("base_forward", 0.05); clock.t += 0.05
        clock.t += 0.05  # untimed
        c.image_done()
    assert len(lines) == 1
    line = lines[0]
    assert line.startswith("[stage-timing] n=2 wall=1000ms/img cpu=800ms/img characters=800ms(80%)")
    assert "fetch=100ms(10%)" in line and "base_forward=50ms(5%)" in line and "other=50ms(5%)" in line
    assert c.images == 0 and c.totals == {}


def test_a_stage_that_raises_is_still_timed():
    clock = Fake()
    c = StageClock(0, clock=clock, cpu=Fake())
    try:
        with c.stage("decode"):
            clock.t += 0.2
            raise ValueError
    except ValueError:
        pass
    assert c.totals == {"decode": 0.2}

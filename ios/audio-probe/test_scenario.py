"""Run the complete schedule against a controlled clock without touching the game."""
import json
import queue
import threading
import unittest
from unittest.mock import patch

import scenario as case


class Timeline:
    """Zero-duration waits which preserve deadlines and skip real sleep."""
    def __init__(self):
        self.start = self.now = 40000.
        self.suspended = 0.
        self.cancelled = False
        self.segment = 1
        self.waits = []

    def clock(self, tick):
        return self.now, self.start, self.segment, self.cancelled

    def wait(self, delay):
        self.waits.append(delay)
        self.now += delay + self.suspended
        self.suspended = 0

    def is_set(self):
        return self.cancelled


def empty_results():
    return {key: dict(ok=0, bg=0, attempts=0, maxMs=0) for key in case.CHANNELS}


class ScenarioTests(unittest.TestCase):
    def test_full_run(self):
        clock = Timeline()
        q = queue.SimpleQueue()
        rows = empty_results()
        attempts = []

        def network(channel, port):
            attempts.append((clock.now - clock.start, channel))
            clock.now += .05

        with patch.object(case, "check", network):
            case.network_job(clock.clock, clock, q, 1234, clock.start, 4200)
        self.assertTrue(case.collect(rows, q))
        for key in case.CHANNELS:
            self.assertEqual((rows[key]["ok"], rows[key]["bg"], rows[key]["attempts"]), (15, 15, 15))
            self.assertEqual(rows[key]["last"], 4170)
        self.assertEqual([t for t, key in attempts if key == "http"],
                         [15,300,600,900,1200,1500,1800,2100,2400,2700,3000,3300,3601,3900,4170])
        self.assertEqual(case.schedule(180), [15, 150])
        self.assertEqual(case.schedule(600), [15, 300, 570])

    def test_cooldown_single_wait_and_delay(self):
        for delay, segment in ((0, 1), (4.5, 1), (70, 0), (650, 0)):
            with self.subTest(delay=delay):
                clock = Timeline()
                clock.suspended = delay
                clock.segment = segment
                q = queue.SimpleQueue()
                case.due_job(clock.clock, clock, q, clock.start, 4200)
                self.assertEqual(clock.waits, [3601])
                results = {}
                case.collect(results, q)
                if delay < 599:
                    self.assertEqual(results["due"], {"delay":delay, "background":bool(segment)})
                else:
                    self.assertNotIn("due", results)

    def test_missed_slots_no_catchup_and_mixed_foreground(self):
        clock = Timeline()
        clock.suspended = 600
        q = queue.SimpleQueue()
        results = empty_results()
        def network(channel, port):
            if channel == "ws":
                clock.segment += 1
            if channel == "https":
                raise TimeoutError("private context must not be sent")
        with patch.object(case, "check", network):
            case.network_job(clock.clock, clock, q, 1234, clock.start, 4200)
        case.collect(results, q)
        self.assertEqual(results["http"]["attempts"], 13)
        self.assertEqual(results["http"]["bg"], 13)
        self.assertEqual(results["ws"]["ok"], 13)
        self.assertEqual(results["ws"]["bg"], 0)
        self.assertEqual(results["https"]["ok"], 0)
        self.assertEqual(results["https"]["lastError"], "4170s TimeoutError")

    def test_stop_and_failure(self):
        clock = Timeline()
        q = queue.SimpleQueue()
        clock.cancelled = True
        with patch.object(case, "check") as check:
            case.network_job(clock.clock, clock, q, 1234, clock.start, 4200)
            case.due_job(clock.clock, clock, q, clock.start, 4200)
            self.assertTrue(q.empty())
            check.assert_not_called()
        clock.cancelled = False
        def offline(channel, port):
            if channel == "https":
                raise TimeoutError("private address")
        with patch.object(case, "check", side_effect=offline) as check, patch.object(case.time, "sleep"):
            messages = [json.loads(s) for s in case.report(clock.clock, 4200)]
        self.assertEqual(check.call_count, 4)
        self.assertEqual(messages[-1], {"kind":"error", "stage":"HTTPS", "error":"TimeoutError"})
        self.assertFalse(any(m["kind"] == "prepared" for m in messages))

    def test_loopback(self):
        # This test never uses the public endpoint.
        with case.http_server() as port:
            case.check("http", port)
            case.check("ws", port)

    def test_late_tick_is_not_synthesized(self):
        clock = Timeline()
        clock.suspended = 1800
        end = clock.start + 1
        self.assertEqual(case.wait_until(clock.clock, clock, end)[0] - end, 1800)
        stop = threading.Event()
        stop.set()
        self.assertIsNone(case.wait_until(clock.clock, stop, end))


if __name__ == "__main__":
    unittest.main()

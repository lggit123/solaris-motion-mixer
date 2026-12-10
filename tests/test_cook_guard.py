import unittest

from PySide6 import QtCore, QtTest, QtWidgets

from motion_mixer_v2 import cook_guard


class CookGuardTest(unittest.TestCase):
    def setUp(self):
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.calls = []

    def tearDown(self):
        QtTest.QTest.qWait(cook_guard.RETRY_MS * 3)
        self.assertFalse(cook_guard._pending)

    def test_deferred_calls_keep_arrival_order_after_the_cook(self):
        record = cook_guard.defer_while_cooking(self.calls.append)
        cook_guard.guarded_cook(lambda: record('press'))()
        record('release')
        self.assertEqual(self.calls, [])
        QtTest.QTest.qWait(cook_guard.RETRY_MS * 3)
        self.assertEqual(self.calls, ['press', 'release'])
        record('move')
        self.assertEqual(self.calls, ['press', 'release', 'move'])

    def test_deferred_call_waits_while_a_cook_is_still_running(self):
        record = cook_guard.defer_while_cooking(self.calls.append)

        @cook_guard.guarded_cook
        def long_cook():
            record('during')
            QtTest.QTest.qWait(cook_guard.RETRY_MS * 3)
            self.assertEqual(self.calls, [])

        long_cook()
        QtTest.QTest.qWait(cook_guard.RETRY_MS * 3)
        self.assertEqual(self.calls, ['during'])

    def test_deleted_receiver_is_skipped_and_later_calls_still_run(self):
        class Receiver(QtCore.QObject):
            @cook_guard.defer_while_cooking
            def call(inner, value):
                self.calls.append(value)

        doomed, kept = Receiver(), Receiver()

        @cook_guard.guarded_cook
        def cook():
            doomed.call('doomed')
            kept.call('kept')

        cook()
        import shiboken6
        shiboken6.delete(doomed)
        QtTest.QTest.qWait(cook_guard.RETRY_MS * 3)
        self.assertEqual(self.calls, ['kept'])

    def test_failing_deferred_call_does_not_block_the_queue(self):
        def fail(value):
            raise RuntimeError(value)
        failing = cook_guard.defer_while_cooking(fail)
        record = cook_guard.defer_while_cooking(self.calls.append)

        @cook_guard.guarded_cook
        def cook():
            failing('boom')
            record('after')

        cook()
        QtTest.QTest.qWait(cook_guard.RETRY_MS * 3)
        self.assertEqual(self.calls, ['after'])


if __name__ == '__main__':
    unittest.main()

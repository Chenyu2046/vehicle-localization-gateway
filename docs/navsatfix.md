# Standard GNSS topic: what users actually receive

Set a route's `egress.fix_type` to `navsatfix`. The data topic uses
`sensor_msgs/msg/NavSatFix`, best effort / volatile / KeepLast(16); subscribe
to the independent health topic with reliable / transient local / KeepLast(1).
If configured, an audit topic carries VLG2 origin/output identities; it is not
a replacement for the typed message. Unconfigured single-source operation
continues to use VLG1.

* Acquisition, not publication, populates the ROS stamp. A start-up clock
  anchor translates the provider's steady timestamp into Unix time. This test
  uses processes on **one** host/time base; remote hardware requires an
  explicit clock synchronization contract.
* Latitude/longitude are preserved. Unknown altitude is IEEE NaN, unknown
  covariance is type 0. The simulator reports GPS + STATUS_FIX regardless of
  failover; downstream policy reads gateway health separately.
* A configurable distance check compares a new source with the last position
  **actually published**: distance ≤ margin + maximum speed × capture interval.
  An impossible jump is accounted as position_inconsistent; a plausible fresh
  sample can resume without consuming an output sequence for the rejection.

## Verification

Run `ctest --test-dir build -R 'navsatfix_real_dds|position_guard|capture_clock' -V`.
Set `VLG_NAV_TEST_REPORT=/tmp/nav-real.json` for a machine-readable result.
The integration test runs the actual gateway and two vSomeIP providers,
captures a fix, delays delivery by 80 ms, then kills the active provider.
A real rclpy participant reads NavSatFix, VLG2 and health. One Linux amd64
loopback run matched 5 primary and 4 backup fixes; minimum capture age was
81.14 ms; maximum stamp-conversion difference from VLG2 was 0.002118 ms.
These are example measurements, not thresholds or synchronized field results.
The impossible 500 m step has both deterministic and full-stack A/B tests. Run `python3 tests/position_handover_test.py build` on the ROS-equipped host; the guard-off arm delivers the jumped position, whereas the guard-on arm must reject it and subsequently deliver normal fixes to an independent typed subscriber.

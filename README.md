# Vehicle Localization Gateway

A C++ testbed for forwarding simulated GNSS from SOME/IP to ROS 2/DDS, with an explicit check for stale source samples. This is an in-development software demonstration, not a production vehicle system or an AUTOSAR Adaptive implementation.

Planned validation compares direct forwarding with a freshness policy on the same trace: unchanged coordinates with fresh samples, a frozen source that replays its last sample, a provider restart, and a slow subscriber. Results will be published only after reproducible runs.

Reference design: [Azumi Lab, Saitama University: ROS 2 / AUTOSAR AP Bridge Converter](https://github.com/azu-lab/ROS2_AUTOSARAP_Bridge_Converter/tree/40231ce), Apache-2.0. The reference authors and applicable third-party notices will be retained wherever their code is reused.

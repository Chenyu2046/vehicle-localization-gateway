cmake_minimum_required(VERSION 3.16)
project(vehicle_localization_gateway VERSION 0.1.0 LANGUAGES CXX)
include(CTest)
option(VLG_FULL_STACK "Build the real vSomeIP + ROS 2 applications" ON)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
include(GNUInstallDirs)
include(CMakePackageConfigHelpers)
add_library(vlg_core INTERFACE)
target_compile_features(vlg_core INTERFACE cxx_std_17)
target_include_directories(vlg_core INTERFACE
  "$<BUILD_INTERFACE:${PROJECT_SOURCE_DIR}/include>"
  "$<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>")
set_target_properties(vlg_core PROPERTIES EXPORT_NAME core)
install(TARGETS vlg_core EXPORT vlg_core_targets)
install(FILES include/vlg/timeline.hpp include/vlg/freshness.hpp include/vlg/telemetry.hpp include/vlg/wire.hpp
  DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}/vlg")
set(vlg_package_destination "${CMAKE_INSTALL_LIBDIR}/cmake/vlg")
install(EXPORT vlg_core_targets NAMESPACE vlg:: FILE vlgConfig.cmake DESTINATION "${vlg_package_destination}")
write_basic_package_version_file("${CMAKE_CURRENT_BINARY_DIR}/vlgConfigVersion.cmake"
  VERSION "${PROJECT_VERSION}" COMPATIBILITY SameMinorVersion ARCH_INDEPENDENT)
install(FILES "${CMAKE_CURRENT_BINARY_DIR}/vlgConfigVersion.cmake" DESTINATION "${vlg_package_destination}")

if(BUILD_TESTING)
  add_test(NAME vlg_sdk_install COMMAND "${CMAKE_COMMAND}"
    "-DVLG_BUILD=${CMAKE_CURRENT_BINARY_DIR}"
    "-DVLG_SOURCE=${CMAKE_CURRENT_SOURCE_DIR}"
    "-DVLG_CTEST=${CMAKE_CTEST_COMMAND}"
    -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/check_sdk_install.cmake")
  set_tests_properties(vlg_sdk_install PROPERTIES TIMEOUT 45)
  foreach(name IN ITEMS freshness freshness_replay wire)
    add_executable(vlg_${name}_test tests/${name}_test.cpp)
    target_link_libraries(vlg_${name}_test PRIVATE vlg_core)
    target_compile_options(vlg_${name}_test PRIVATE -Wall -Wextra -Wpedantic)
    add_test(NAME vlg_${name}_test COMMAND vlg_${name}_test)
  endforeach()
endif()

if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
  add_executable(vlg_telemetry src/telemetry.cpp)
  target_link_libraries(vlg_telemetry PRIVATE vlg_core)
  target_compile_options(vlg_telemetry PRIVATE -Wall -Wextra -Wpedantic)
  install(TARGETS vlg_telemetry RUNTIME DESTINATION bin)
  if(BUILD_TESTING)
    add_executable(vlg_telemetry_test tests/telemetry_test.cpp)
    target_link_libraries(vlg_telemetry_test PRIVATE vlg_core)
    target_compile_options(vlg_telemetry_test PRIVATE -Wall -Wextra -Wpedantic)
    add_test(NAME vlg_telemetry_test COMMAND vlg_telemetry_test)
    find_package(Python3 3.8 QUIET COMPONENTS Interpreter)
    if(Python3_Interpreter_FOUND)
      add_test(NAME vlg_telemetry_udp
        COMMAND "${Python3_EXECUTABLE}" "${PROJECT_SOURCE_DIR}/tests/check_telemetry_udp.py"
        "$<TARGET_FILE:vlg_telemetry>")
      add_test(NAME vlg_telemetry_restart
        COMMAND "${Python3_EXECUTABLE}" "${PROJECT_SOURCE_DIR}/tests/check_telemetry_restart.py"
        "$<TARGET_FILE:vlg_telemetry>")
      set_tests_properties(vlg_telemetry_udp vlg_telemetry_restart PROPERTIES TIMEOUT 25)
    endif()
  endif()
endif()

if(VLG_FULL_STACK)
  find_package(ament_cmake REQUIRED)
  find_package(rclcpp REQUIRED)
  find_package(std_msgs REQUIRED)
  find_package(Threads REQUIRED)
  add_subdirectory(transport)
  add_executable(vlg_provider src/provider.cpp)
  add_executable(vlg_gateway src/gateway.cpp)
  add_executable(vlg_listener src/listener.cpp)
  target_link_libraries(vlg_provider PRIVATE vlg_core vlg_someip Threads::Threads)
  target_link_libraries(vlg_gateway PRIVATE vlg_core vlg_someip Threads::Threads)
  target_link_libraries(vlg_listener PRIVATE vlg_core Threads::Threads)
  ament_target_dependencies(vlg_gateway PUBLIC rclcpp std_msgs)
  ament_target_dependencies(vlg_listener PUBLIC rclcpp std_msgs)
  if(BUILD_TESTING)
    find_package(Python3 3.10 REQUIRED COMPONENTS Interpreter)
    add_executable(vlg_listener_use_probe tests/listener_use_probe.cpp)
    target_link_libraries(vlg_listener_use_probe PRIVATE vlg_core Threads::Threads)
    ament_target_dependencies(vlg_listener_use_probe PUBLIC rclcpp std_msgs)
    add_test(NAME vlg_listener_use_boundary
      COMMAND "${Python3_EXECUTABLE}" "${PROJECT_SOURCE_DIR}/tests/check_listener_use.py"
      "$<TARGET_FILE:vlg_listener>" "$<TARGET_FILE:vlg_listener_use_probe>")
    set_tests_properties(vlg_listener_use_boundary PROPERTIES TIMEOUT 50 RESOURCE_LOCK vlg_dds_89
      ENVIRONMENT "ROS_DOMAIN_ID=89;ROS_LOCALHOST_ONLY=0;RMW_IMPLEMENTATION=rmw_fastrtps_cpp;FASTRTPS_DEFAULT_PROFILES_FILE=${PROJECT_SOURCE_DIR}/deploy/fastdds-shm.xml")
  endif()
  install(TARGETS vlg_provider vlg_gateway vlg_listener RUNTIME DESTINATION bin)
endif()

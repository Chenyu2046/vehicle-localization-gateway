cmake_minimum_required(VERSION 3.16)
if(CMAKE_SOURCE_DIR STREQUAL CMAKE_CURRENT_SOURCE_DIR)
  project(vlg_someip_adapter LANGUAGES CXX)
  include(CTest)
endif()

find_package(Threads REQUIRED)
find_package(vsomeip3 3.5.11 CONFIG REQUIRED)

# Compile the reference GNSS deployment identifiers into the adapter. We do
# not use a CommonAPI generator or claim compatibility with its String type.
set(gnss_source "${CMAKE_CURRENT_SOURCE_DIR}/third_party/azu-lab/string")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
  "${gnss_source}/gnss.fdepl" "${gnss_source}/gnss.fidl")
file(READ "${gnss_source}/gnss.fdepl" gnss_fdepl)
file(READ "${gnss_source}/gnss.fidl" gnss_fidl)
foreach(id IN ITEMS ServiceID InstanceID EventID EventGroups)
  if(NOT gnss_fdepl MATCHES "SomeIp${id}[ \t]*=[ \t{]*([0-9]+)")
    message(FATAL_ERROR "Missing SomeIp${id} in GNSS deployment")
  endif()
  set(VLG_${id} "${CMAKE_MATCH_1}")
endforeach()
if(NOT gnss_fdepl MATCHES "SomeIpReliable[ \t]*=[ \t]*true")
  message(FATAL_ERROR "Expected the reliable GNSS event deployment")
endif()
if(NOT gnss_fidl MATCHES "version[ \t{]+major[ \t]+([0-9]+)[ \t]+minor[ \t]+([0-9]+)")
  message(FATAL_ERROR "Missing GNSS interface version")
endif()
set(VLG_major "${CMAKE_MATCH_1}")
set(VLG_minor "${CMAKE_MATCH_2}")
configure_file(src/deployment.hpp.in deployment.hpp @ONLY)

add_library(vlg_someip STATIC src/someip.cpp)
target_include_directories(vlg_someip PUBLIC include PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")
target_compile_features(vlg_someip PUBLIC cxx_std_17)
target_link_libraries(vlg_someip PRIVATE vsomeip3 Threads::Threads)

# Isolated local integration rig: do not tie router lifetime to a fault-injected source.
add_executable(vlg_local_router src/local_router.cpp)
target_link_libraries(vlg_local_router PRIVATE vsomeip3 Threads::Threads)
install(TARGETS vlg_local_router RUNTIME DESTINATION bin)

if(BUILD_TESTING)
  find_package(Python3 3.8 REQUIRED COMPONENTS Interpreter)
  add_executable(vlg_transport_probe tests/probe.cpp)
  target_link_libraries(vlg_transport_probe PRIVATE vlg_someip)
  add_test(NAME vlg_gnss_deployment
    COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/scripts/derive_local.py" --check)
  add_test(NAME vlg_transport_local
    COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/tests/run.py"
            "$<TARGET_FILE:vlg_transport_probe>" "${CMAKE_CURRENT_SOURCE_DIR}/config/local.json")
  set_tests_properties(vlg_transport_local PROPERTIES TIMEOUT 45 RESOURCE_LOCK vlg_local)
endif()

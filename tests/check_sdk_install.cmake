# Install into a private temporary tree and move the prefix before consuming it.
# This catches accidental references to the original build or install path.
string(RANDOM LENGTH 12 ALPHABET 0123456789abcdef serial)
set(test_root "${VLG_BUILD}/sdk-test-${serial}")
file(MAKE_DIRECTORY "${test_root}")
function(require_process)
  execute_process(COMMAND ${ARGV} RESULT_VARIABLE result)
  if(NOT "${result}" STREQUAL "0")
    message(FATAL_ERROR "SDK check failed (${result}): ${ARGV}")
  endif()
endfunction()
require_process("${CMAKE_COMMAND}" --install "${VLG_BUILD}" --prefix "${test_root}/original")
file(RENAME "${test_root}/original" "${test_root}/relocated")
file(COPY "${VLG_SOURCE}/tests/sdk_consumer/" DESTINATION "${test_root}/consumer")
require_process("${CMAKE_COMMAND}" -S "${test_root}/consumer" -B "${test_root}/consumer-build"
                "-DVLG_STAGED_PREFIX=${test_root}/relocated")
require_process("${CMAKE_COMMAND}" --build "${test_root}/consumer-build")
require_process("${CMAKE_COMMAND}" -E chdir "${test_root}/consumer-build" "${VLG_CTEST}" --output-on-failure)

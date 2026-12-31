add_macos_obs_module(solin-recording-audio CoreAudio Foundation)

add_executable(solin-recording-audio-queue-tests)
set_target_properties(solin-recording-audio-queue-tests
    PROPERTIES C_STANDARD 17 C_STANDARD_REQUIRED YES)
target_link_libraries(solin-recording-audio-queue-tests PRIVATE Threads::Threads)
add_test(NAME recording_audio_packet_queue COMMAND solin-recording-audio-queue-tests)
set_tests_properties(recording_audio_packet_queue PROPERTIES TIMEOUT 10)

# Packaging hashes the same declared files used by these targets.
set(inputs_file "${CMAKE_CURRENT_SOURCE_DIR}/build-inputs.txt")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${inputs_file}")
file(STRINGS "${inputs_file}" recording_inputs)
foreach(input IN LISTS recording_inputs)
    string(REPLACE " " ";" entry "${input}")
    list(GET entry 0 target)
    list(GET entry 1 source)
    target_sources(${target} PRIVATE "${source}")
endforeach()

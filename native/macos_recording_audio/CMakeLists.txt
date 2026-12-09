enable_language(OBJC)

add_library(solin-recording-audio MODULE)
set_target_properties(solin-recording-audio PROPERTIES
    PREFIX "" SUFFIX ".dylib"
    OBJC_STANDARD 17 OBJC_STANDARD_REQUIRED YES OBJC_VISIBILITY_PRESET hidden
    BUILD_WITH_INSTALL_RPATH YES
    INSTALL_RPATH "@loader_path/../Frameworks"
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}")
target_compile_options(solin-recording-audio PRIVATE -fobjc-arc -Werror=unguarded-availability)
target_include_directories(solin-recording-audio SYSTEM PRIVATE
    "${SOLIN_OBS_ROOT}/libobs" "${SOLIN_OBS_ROOT}/generated"
    "${SOLIN_FFMPEG_ROOT}/include")
target_link_libraries(solin-recording-audio PRIVATE
    "${SOLIN_OBS_RUNTIME}/Frameworks/libobs.framework/Versions/A/libobs")
foreach(framework AudioToolbox CoreAudio CoreGraphics CoreMedia Foundation IOKit ScreenCaptureKit)
    find_library(${framework}_LIBRARY ${framework} REQUIRED)
    target_link_libraries(solin-recording-audio PRIVATE "${${framework}_LIBRARY}")
endforeach()

add_executable(solin-recording-audio-queue-tests)
add_executable(solin-recording-audio-screen-recovery-tests)
set_target_properties(solin-recording-audio-queue-tests solin-recording-audio-screen-recovery-tests
    PROPERTIES C_STANDARD 17 C_STANDARD_REQUIRED YES)
target_link_libraries(solin-recording-audio-queue-tests PRIVATE Threads::Threads)
add_test(NAME recording_audio_packet_queue COMMAND solin-recording-audio-queue-tests)
add_test(NAME recording_audio_screen_recovery COMMAND solin-recording-audio-screen-recovery-tests)
set_tests_properties(recording_audio_packet_queue recording_audio_screen_recovery PROPERTIES TIMEOUT 10)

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

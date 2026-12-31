if(APPLE)
    add_macos_obs_module(solin-window-capture
        Foundation AppKit ScreenCaptureKit IOSurface CoreVideo CoreMedia CoreGraphics)
    target_sources(solin-window-capture PRIVATE macos.m)
    return()
endif()

set(capture "${SOLIN_OBS_ROOT}/plugins/win-capture")
add_library(solin-window-capture MODULE
    module.c
    "${capture}/window-capture.c"
    "${capture}/dc-capture.c"
    "${capture}/audio-helpers.c")
set_target_properties(solin-window-capture PROPERTIES
    PREFIX "" C_STANDARD 17 C_STANDARD_REQUIRED YES)
target_include_directories(solin-window-capture SYSTEM PRIVATE
    "${capture}" "${SOLIN_OBS_ROOT}/libobs-winrt"
    "${SOLIN_OBS_ROOT}/libobs" "${SOLIN_OBS_ROOT}/generated"
    "${SOLIN_OBS_ROOT}/deps/w32-pthreads")
target_compile_options(solin-window-capture PRIVATE /utf-8 /W3)
target_compile_definitions(solin-window-capture PRIVATE UNICODE _UNICODE NOMINMAX _CRT_SECURE_NO_WARNINGS)
target_link_options(solin-window-capture PRIVATE /Brepro)
target_link_libraries(solin-window-capture PRIVATE Solin::obs Solin::pthreads user32 gdi32)

set(destination "core/solin-window-capture")
install(TARGETS solin-window-capture DESTINATION "${destination}" COMPONENT window_capture)
install(FILES "${capture}/data/locale/en-US.ini" DESTINATION "${destination}/data/locale" COMPONENT window_capture)
install(FILES "${SOLIN_OBS_ROOT}/COPYING" DESTINATION "${destination}/data" COMPONENT window_capture)

include_guard(GLOBAL)

function(solin_add_virtual_camera_filter)
    if(NOT WIN32 OR NOT MSVC)
        message(FATAL_ERROR
            "The Solin DirectShow virtual-camera filter requires MSVC on Windows"
        )
    endif()

    if(NOT IS_DIRECTORY "${SOLIN_BASECLASSES}" OR NOT IS_DIRECTORY "${SOLIN_LIBYUV}")
        message(FATAL_ERROR "Prepare the pinned sources with python -m tools.native virtual-camera")
    endif()

    set(baseclasses_sources
        amextra.cpp amfilter.cpp amvideo.cpp arithutil.cpp combase.cpp cprop.cpp
        ctlutil.cpp ddmm.cpp dllentry.cpp dllsetup.cpp mtype.cpp outputq.cpp
        perflog.cpp pstream.cpp pullpin.cpp refclock.cpp renbase.cpp schedule.cpp
        seekpt.cpp source.cpp strmctl.cpp sysclock.cpp transfrm.cpp transip.cpp
        videoctl.cpp vtrans.cpp winctrl.cpp winutil.cpp wxdebug.cpp wxlist.cpp
        wxutil.cpp
    )
    list(TRANSFORM baseclasses_sources PREPEND "${SOLIN_BASECLASSES}/")
    add_library(solin_directshow_baseclasses STATIC ${baseclasses_sources})
    target_include_directories(solin_directshow_baseclasses PUBLIC "${SOLIN_BASECLASSES}")
    target_compile_definitions(solin_directshow_baseclasses
        PRIVATE UNICODE _UNICODE WIN32_LEAN_AND_MEAN
                WINVER=0x0A00 _WIN32_WINNT=0x0A00
    )
    target_compile_options(solin_directshow_baseclasses
        PRIVATE /W3 /wd4100 /wd4244 /wd4267 /wd4596 /wd4996
                /permissive /Zc:strictStrings- /EHsc
    )

    file(GLOB libyuv_sources CONFIGURE_DEPENDS
        "${SOLIN_LIBYUV}/source/*.cc"
    )
    add_library(solin_virtual_camera_libyuv STATIC ${libyuv_sources})
    target_include_directories(solin_virtual_camera_libyuv
        PUBLIC "${SOLIN_LIBYUV}/include"
    )
    target_compile_definitions(solin_virtual_camera_libyuv
        PRIVATE LIBYUV_DISABLE_JPEG
    )
    target_compile_options(solin_virtual_camera_libyuv
        PRIVATE /W3 /wd4100 /wd4244 /wd4267 /wd4701 /permissive- /EHsc
    )

    add_library(solin_virtual_camera_frame_adapter STATIC
        windows/directshow_virtual_camera/frame_adapter.cpp
        windows/directshow_virtual_camera/media_profiles.cpp
    )
    target_include_directories(solin_virtual_camera_frame_adapter
        PUBLIC
            "${CMAKE_CURRENT_SOURCE_DIR}/include"
            "${CMAKE_CURRENT_SOURCE_DIR}/windows/directshow_virtual_camera"
    )
    solin_camera_target(solin_virtual_camera_frame_adapter)
    target_compile_definitions(solin_virtual_camera_frame_adapter
        PRIVATE UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX
                WINVER=0x0A00 _WIN32_WINNT=0x0A00
    )
    target_link_libraries(solin_virtual_camera_frame_adapter
        PUBLIC solin_virtual_camera_libyuv
        PRIVATE gdi32 user32
    )

    set(filter_targets solin-virtual-camera)
    if(SOLIN_VIRTUAL_CAMERA_BUILD_TESTS)
        list(APPEND filter_targets solin-virtual-camera-test)
    endif()
    foreach(filter_target IN LISTS filter_targets)
        add_library(${filter_target} SHARED
            windows/directshow_virtual_camera/broker_client.cpp
            windows/directshow_virtual_camera/filter.cpp
            windows/directshow_virtual_camera/module.cpp
            windows/directshow_virtual_camera/standby_resources.rc
            windows/directshow_virtual_camera/solin_virtual_camera.def
        )
        target_include_directories(${filter_target}
            PRIVATE
                "${CMAKE_CURRENT_SOURCE_DIR}/include"
                "${CMAKE_CURRENT_SOURCE_DIR}/windows/directshow_virtual_camera"
        )
        target_compile_features(${filter_target} PRIVATE cxx_std_20)
        target_compile_definitions(${filter_target}
            PRIVATE UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX
                    WINVER=0x0A00 _WIN32_WINNT=0x0A00
        )
        target_compile_options(${filter_target}
            PRIVATE /W4 /WX /wd4324 /wd4596 /permissive /Zc:strictStrings- /EHsc
        )
        target_link_options(${filter_target}
            PRIVATE /DYNAMICBASE /NXCOMPAT /CETCOMPAT /GUARD:CF
        )
        target_link_libraries(${filter_target}
            PRIVATE
                solin_directshow_baseclasses
                solin_virtual_camera_frame_adapter
                solin_virtual_camera_transport
                solin_virtual_camera_libyuv
                advapi32
                bcrypt
                gdi32
                ole32
                oleaut32
                quartz
                strmiids
                user32
                uuid
                winmm
        )
    endforeach()
    if(SOLIN_VIRTUAL_CAMERA_BUILD_TESTS)
        target_compile_definitions(solin-virtual-camera-test
            PRIVATE SOLIN_VIRTUAL_CAMERA_TEST_ENDPOINT
        )
        target_include_directories(solin-virtual-camera-test
            PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/tests"
        )
        set_target_properties(solin-virtual-camera-test PROPERTIES
            OUTPUT_NAME "solin-virtual-camera"
            RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/test"
            ARCHIVE_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/test"
        )
    endif()
    if(CMAKE_SIZEOF_VOID_P EQUAL 8)
        set(filter_architecture x64)
    else()
        set(filter_architecture x86)
    endif()
    install(TARGETS solin-virtual-camera
        RUNTIME DESTINATION "virtual-camera/${filter_architecture}"
    )
    install(FILES
        third_party/directshow-baseclasses.LICENSE
        third_party/libyuv.LICENSE
        DESTINATION virtual-camera/share/licenses/solin-virtual-camera
    )

    if(SOLIN_VIRTUAL_CAMERA_BUILD_TESTS)
        add_executable(solin-virtual-camera-broker-probe
            tests/broker_frame_probe.cpp
            windows/directshow_virtual_camera/broker_client.cpp
        )
        target_include_directories(solin-virtual-camera-broker-probe
            PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/windows/directshow_virtual_camera"
        )
        target_compile_definitions(solin-virtual-camera-broker-probe
            PRIVATE UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX
                    WINVER=0x0A00 _WIN32_WINNT=0x0A00
        )
        target_link_libraries(solin-virtual-camera-broker-probe
            PRIVATE solin_virtual_camera_transport bcrypt
        )
        solin_camera_target(solin-virtual-camera-broker-probe)
        add_executable(solin-virtual-camera-filter-tests
            tests/directshow_virtual_camera_tests.cpp
        )
        target_include_directories(solin-virtual-camera-filter-tests
            PRIVATE
                "${CMAKE_CURRENT_SOURCE_DIR}/include"
                "${CMAKE_CURRENT_SOURCE_DIR}/windows/directshow_virtual_camera"
                "${SOLIN_BASECLASSES}"
        )
        target_compile_features(solin-virtual-camera-filter-tests PRIVATE cxx_std_20)
        target_compile_definitions(solin-virtual-camera-filter-tests
            PRIVATE UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX
                    WINVER=0x0A00 _WIN32_WINNT=0x0A00
        )
        target_compile_options(solin-virtual-camera-filter-tests
            PRIVATE /W4 /WX /wd4596 /permissive /Zc:strictStrings- /EHsc
        )
        target_link_libraries(solin-virtual-camera-filter-tests
            PRIVATE
                solin_directshow_baseclasses
                solin_virtual_camera_transport
                solin_virtual_camera_frame_adapter
                ole32
                oleaut32
                strmiids
                uuid
                winmm
        )
        add_dependencies(solin-virtual-camera-filter-tests
            solin-virtual-camera-test solin-virtual-camera
        )
        function(camera_graph_test name)
            add_test(NAME ${name} COMMAND solin-virtual-camera-filter-tests
                $<TARGET_FILE:solin-virtual-camera-test> ${ARGN}
            )
            set_tests_properties(${name} PROPERTIES TIMEOUT 45)
        endfunction()

        camera_graph_test(directshow-virtual-camera-filter)
        camera_graph_test(directshow-virtual-camera-filter-backpressure --slow-consumer)
        camera_graph_test(directshow-virtual-camera-freshness-nv12 --frame-freshness)
        camera_graph_test(directshow-virtual-camera-freshness-yuy2 --frame-freshness-yuy2)
        camera_graph_test(directshow-virtual-camera-stale-reconnect --stale-reconnect)

        function(camera_frame_test name source suffix)
            set(target solin-virtual-camera-${name}${suffix})
            add_executable(${target} tests/${source}.cpp)
            solin_camera_target(${target})
            add_test(NAME directshow-virtual-camera-${name} COMMAND ${target})
        endfunction()

        camera_frame_test(frame-cadence directshow_frame_cadence_tests -tests)
        target_include_directories(solin-virtual-camera-frame-cadence-tests
            PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/windows/directshow_virtual_camera"
        )
        camera_frame_test(frame-adapter directshow_frame_adapter_tests -tests)
        target_link_libraries(solin-virtual-camera-frame-adapter-tests
            PRIVATE solin_virtual_camera_frame_adapter
        )
        if(SOLIN_VIRTUAL_CAMERA_BENCHMARK)
            camera_frame_test(frame-adapter-benchmark directshow_frame_adapter_benchmark "")
            target_link_libraries(solin-virtual-camera-frame-adapter-benchmark
                PRIVATE solin_virtual_camera_frame_adapter
            )
            set_tests_properties(directshow-virtual-camera-frame-adapter-benchmark PROPERTIES
                CONFIGURATIONS "Release;RelWithDebInfo"
                LABELS performance
                TIMEOUT 60
            )
        endif()
    endif()
endfunction()

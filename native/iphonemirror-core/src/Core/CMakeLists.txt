set(IPHONEMIRROR_CORE_SOURCES
    resources/iPhoneMirror.Core.rc
    src/CoreApi.cpp
    src/Logging.cpp
    src/Protocol/Plist.cpp
    src/Protocol/QuickTimePacket.cpp
    src/Protocol/QuickTimeSession.cpp
    src/Transport/Socket.cpp
    src/Transport/UsbMuxClient.cpp
    src/Transport/QtUsbTransport.cpp
    src/Transport/AppleUsbSelection.cpp
    src/Transport/UsbDkDeviceCatalog.cpp
    src/Transport/LibUsb0Transport.cpp
    src/Device/AppleUsbDiscovery.cpp
    src/Device/LibUsb0DeviceMode.cpp
    src/Device/DeviceManager.cpp
    src/Capture/CaptureSession.cpp
    src/Capture/SessionMuxBridge.cpp
    src/Capture/WirelessReceiverHub.cpp
    src/Capture/WirelessCaptureSession.cpp
    src/Media/H264.cpp
    src/Media/CoreMedia.cpp
    src/Media/MediaFoundationDecoder.cpp
    src/Audio/WasapiRenderer.cpp
    src/Renderer/D3D11PreviewRenderer.cpp
)

add_library(iPhoneMirror.Core SHARED ${IPHONEMIRROR_CORE_SOURCES})

target_compile_definitions(iPhoneMirror.Core PRIVATE
    IPHONEMIRROR_CORE_EXPORTS
    UNICODE
    _UNICODE
    WIN32_LEAN_AND_MEAN
    NOMINMAX
)

target_compile_options(iPhoneMirror.Core PRIVATE
    /W4
    /permissive-
    /utf-8
    /EHsc
)

target_include_directories(iPhoneMirror.Core
    PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/include
    PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/src
        ${PROJECT_SOURCE_DIR}/src/WirelessHost
        ${PROJECT_SOURCE_DIR}/third_party/libusb/include
        ${PROJECT_SOURCE_DIR}/third_party/libusb-win32/include
)

target_link_libraries(iPhoneMirror.Core PRIVATE
    ws2_32
    bcrypt
    setupapi
    cfgmgr32
    advapi32
    mfplat
    mf
    mfuuid
    wmcodecdspuuid
    d3d11
    d3dcompiler
    dcomp
    dxgi
    ole32
    avrt
    winhttp
    delayimp
    "${PROJECT_SOURCE_DIR}/third_party/libusb/lib/x64/libusb-1.0.lib"
    "${PROJECT_SOURCE_DIR}/third_party/libusb-win32/lib/x64/libusb0-dynamic.lib"
)
target_link_options(iPhoneMirror.Core PRIVATE /DELAYLOAD:libusb0.dll)

add_custom_command(TARGET iPhoneMirror.Core POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E copy_if_different
        ${PROJECT_SOURCE_DIR}/third_party/libusb/bin/x64/libusb-1.0.dll
        $<TARGET_FILE_DIR:iPhoneMirror.Core>/libusb-1.0.dll
)

set_target_properties(iPhoneMirror.Core PROPERTIES
    OUTPUT_NAME "iPhoneMirror.Core"
    WINDOWS_EXPORT_ALL_SYMBOLS OFF
)

# Required bounded capture helper. Building does not execute it; real-device
# probes below remain opt-in and are never registered as CTest tests.
add_executable(iPhoneMirror.UsbConfigurationSwitch
    tools/UsbConfigurationSwitch.cpp
    src/Device/AppleUsbDiscovery.cpp
    src/Device/LibUsb0DeviceMode.cpp)
target_include_directories(iPhoneMirror.UsbConfigurationSwitch PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/src
    ${PROJECT_SOURCE_DIR}/third_party/libusb-win32/include)
target_compile_definitions(iPhoneMirror.UsbConfigurationSwitch PRIVATE
    UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX)
target_compile_options(iPhoneMirror.UsbConfigurationSwitch PRIVATE
    /W4 /permissive- /utf-8 /EHsc)
target_link_libraries(iPhoneMirror.UsbConfigurationSwitch PRIVATE
    cfgmgr32 setupapi advapi32 bcrypt
    "${PROJECT_SOURCE_DIR}/third_party/libusb-win32/lib/x64/libusb0-dynamic.lib")

if(IPHONEMIRROR_BUILD_TESTS)
    enable_testing()
    add_executable(iPhoneMirror.Core.Tests
        tests/CoreTests.cpp
        src/Protocol/Plist.cpp
        src/Protocol/QuickTimePacket.cpp
        src/Protocol/QuickTimeSession.cpp
        src/Media/H264.cpp
        src/Media/CoreMedia.cpp
        src/Media/MediaFoundationDecoder.cpp
        src/Audio/WasapiRenderer.cpp
        src/Transport/Socket.cpp
        src/Transport/UsbMuxClient.cpp
        src/Transport/QtUsbTransport.cpp
        src/Transport/AppleUsbSelection.cpp
        src/Transport/UsbDkDeviceCatalog.cpp
        src/Transport/LibUsb0Transport.cpp
        src/Device/AppleUsbDiscovery.cpp
        src/Device/LibUsb0DeviceMode.cpp
        src/Capture/CaptureSession.cpp
        src/Capture/SessionMuxBridge.cpp
        src/Capture/WirelessReceiverHub.cpp
        src/Capture/WirelessCaptureSession.cpp
        src/Logging.cpp
    )
    target_include_directories(iPhoneMirror.Core.Tests PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/include
        ${CMAKE_CURRENT_SOURCE_DIR}/src
        ${PROJECT_SOURCE_DIR}/src/WirelessHost
        ${PROJECT_SOURCE_DIR}/third_party/libusb/include
        ${PROJECT_SOURCE_DIR}/third_party/libusb-win32/include
    )
    target_compile_definitions(iPhoneMirror.Core.Tests PRIVATE
        UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX
    )
    target_compile_options(iPhoneMirror.Core.Tests PRIVATE /W4 /permissive- /utf-8 /EHsc)
    target_link_libraries(iPhoneMirror.Core.Tests PRIVATE
        iPhoneMirror.Core
        "${PROJECT_SOURCE_DIR}/third_party/libusb/lib/x64/libusb-1.0.lib"
        "${PROJECT_SOURCE_DIR}/third_party/libusb-win32/lib/x64/libusb0-dynamic.lib"
        mfplat mf mfuuid wmcodecdspuuid d3d11 dxgi
        ole32 advapi32 setupapi cfgmgr32 avrt winhttp
        ws2_32
        bcrypt
        delayimp
    )
    target_link_options(iPhoneMirror.Core.Tests PRIVATE /DELAYLOAD:libusb0.dll)
    add_custom_command(TARGET iPhoneMirror.Core.Tests POST_BUILD
        COMMAND ${CMAKE_COMMAND} -E copy_if_different
            ${PROJECT_SOURCE_DIR}/third_party/libusb/bin/x64/libusb-1.0.dll
            $<TARGET_FILE_DIR:iPhoneMirror.Core.Tests>/libusb-1.0.dll
        COMMAND ${CMAKE_COMMAND} -E copy_directory
            ${CMAKE_CURRENT_SOURCE_DIR}/tests/fixtures
            $<TARGET_FILE_DIR:iPhoneMirror.Core.Tests>/fixtures
    )
    add_test(NAME CoreProtocolTests COMMAND iPhoneMirror.Core.Tests)
    set_tests_properties(CoreProtocolTests PROPERTIES
        WORKING_DIRECTORY $<TARGET_FILE_DIR:iPhoneMirror.Core.Tests>
    )

    add_executable(iPhoneMirror.OutputModeState.Tests
        tests/OutputModeStateTests.cpp)
    target_include_directories(iPhoneMirror.OutputModeState.Tests PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/src)
    target_compile_options(iPhoneMirror.OutputModeState.Tests PRIVATE
        /W4 /permissive- /utf-8 /EHsc)
    add_test(NAME OutputModeStateTests COMMAND iPhoneMirror.OutputModeState.Tests)

    add_executable(iPhoneMirror.UsbConfigurationRestorePolicy.Tests
        tests/UsbConfigurationRestorePolicyTests.cpp)
    target_include_directories(iPhoneMirror.UsbConfigurationRestorePolicy.Tests PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/src)
    target_compile_options(iPhoneMirror.UsbConfigurationRestorePolicy.Tests PRIVATE
        /W4 /permissive- /utf-8 /EHsc)
    add_test(NAME UsbConfigurationRestorePolicyTests
        COMMAND iPhoneMirror.UsbConfigurationRestorePolicy.Tests)

    add_executable(iPhoneMirror.SessionMuxBridge.Tests
        tests/SessionMuxBridgeTests.cpp
        src/Capture/SessionMuxBridge.cpp)
    target_include_directories(iPhoneMirror.SessionMuxBridge.Tests PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/src)
    target_compile_options(iPhoneMirror.SessionMuxBridge.Tests PRIVATE
        /W4 /permissive- /utf-8 /EHsc)
    add_test(NAME SessionMuxBridgeTests
        COMMAND iPhoneMirror.SessionMuxBridge.Tests)

    add_executable(iPhoneMirror.UsbDkDeviceCatalog.Tests
        tests/UsbDkDeviceCatalogTests.cpp
        src/Transport/UsbDkDeviceCatalog.cpp)
    target_include_directories(iPhoneMirror.UsbDkDeviceCatalog.Tests PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/src)
    target_compile_options(iPhoneMirror.UsbDkDeviceCatalog.Tests PRIVATE
        /W4 /permissive- /utf-8 /EHsc)
    add_test(NAME UsbDkDeviceCatalogTests COMMAND iPhoneMirror.UsbDkDeviceCatalog.Tests)

    # This target deliberately supplies fake libusb functions instead of
    # linking libusb-1.0.dll, so capture lifecycle coverage stays offline.
    add_executable(iPhoneMirror.QtUsbLifecycle.Tests
        tests/QtUsbLifecycleTests.cpp
        src/Transport/QtUsbTransport.cpp
        src/Transport/AppleUsbSelection.cpp)
    target_include_directories(iPhoneMirror.QtUsbLifecycle.Tests PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/src
        ${PROJECT_SOURCE_DIR}/third_party/libusb/include)
    target_compile_definitions(iPhoneMirror.QtUsbLifecycle.Tests PRIVATE
        UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX)
    target_compile_options(iPhoneMirror.QtUsbLifecycle.Tests PRIVATE
        /W4 /permissive- /utf-8 /EHsc)
    add_test(NAME QtUsbLifecycleTests COMMAND iPhoneMirror.QtUsbLifecycle.Tests)

    add_executable(iPhoneMirror.LibUsb0DeviceModePolicy.Tests
        tests/LibUsb0DeviceModePolicyTests.cpp)
    target_include_directories(iPhoneMirror.LibUsb0DeviceModePolicy.Tests PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/src)
    target_compile_options(iPhoneMirror.LibUsb0DeviceModePolicy.Tests PRIVATE
        /W4 /permissive- /utf-8 /EHsc)
    add_test(NAME LibUsb0DeviceModePolicyTests
        COMMAND iPhoneMirror.LibUsb0DeviceModePolicy.Tests)

    # Real libusb0 transport, fake user-mode API: never load a driver/DLL.
    add_executable(iPhoneMirror.LibUsb0MuxLifecycle.Tests
        tests/LibUsb0MuxLifecycleTests.cpp
        src/Transport/LibUsb0Transport.cpp
        src/Transport/AppleUsbSelection.cpp)
    target_include_directories(iPhoneMirror.LibUsb0MuxLifecycle.Tests PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/src
        ${PROJECT_SOURCE_DIR}/third_party/libusb/include
        ${PROJECT_SOURCE_DIR}/third_party/libusb-win32/include)
    target_compile_definitions(iPhoneMirror.LibUsb0MuxLifecycle.Tests PRIVATE
        UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX)
    target_compile_options(iPhoneMirror.LibUsb0MuxLifecycle.Tests PRIVATE
        /W4 /permissive- /utf-8 /EHsc)
    add_test(NAME LibUsb0MuxLifecycleTests COMMAND iPhoneMirror.LibUsb0MuxLifecycle.Tests)

    add_executable(iPhoneMirror.InitialUsbConfiguration.Tests
        tests/InitialUsbConfigurationTests.cpp)
    target_include_directories(iPhoneMirror.InitialUsbConfiguration.Tests PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/src)
    target_compile_options(iPhoneMirror.InitialUsbConfiguration.Tests PRIVATE
        /W4 /permissive- /utf-8 /EHsc)
    add_test(NAME InitialUsbConfigurationTests COMMAND iPhoneMirror.InitialUsbConfiguration.Tests)

    if(IPHONEMIRROR_BUILD_DANGEROUS_USB_TOOLS)
        add_executable(iPhoneMirror.LibUsb0Probe
            tools/LibUsb0Probe.cpp
            src/Transport/LibUsb0Transport.cpp
            src/Transport/AppleUsbSelection.cpp
            src/Protocol/QuickTimePacket.cpp
        )
        target_include_directories(iPhoneMirror.LibUsb0Probe PRIVATE
            ${CMAKE_CURRENT_SOURCE_DIR}/src
            ${PROJECT_SOURCE_DIR}/third_party/libusb/include
            ${PROJECT_SOURCE_DIR}/third_party/libusb-win32/include)
        target_compile_options(iPhoneMirror.LibUsb0Probe PRIVATE
            /W4 /permissive- /utf-8 /EHsc)
        target_link_libraries(iPhoneMirror.LibUsb0Probe PRIVATE
            "${PROJECT_SOURCE_DIR}/third_party/libusb-win32/lib/x64/libusb0-dynamic.lib")
    else()
        # Multi-config generators keep artifacts for targets removed from a
        # later configure. Remove the old real-device probe so a default safe
        # build cannot accidentally launch a stale binary.
        foreach(config Debug Release RelWithDebInfo MinSizeRel)
            file(REMOVE
                "${CMAKE_CURRENT_BINARY_DIR}/${config}/iPhoneMirror.LibUsb0Probe.exe")
        endforeach()
        file(REMOVE
            "${CMAKE_CURRENT_BINARY_DIR}/iPhoneMirror.LibUsb0Probe.exe")
    endif()

    if(IPHONEMIRROR_BUILD_DANGEROUS_USB_TOOLS)
    add_executable(iPhoneMirror.PipelineSwitchProbe
        tools/PipelineSwitchProbe.cpp)
    target_include_directories(iPhoneMirror.PipelineSwitchProbe PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/include)
    target_compile_definitions(iPhoneMirror.PipelineSwitchProbe PRIVATE
        UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX)
    target_compile_options(iPhoneMirror.PipelineSwitchProbe PRIVATE
        /W4 /permissive- /utf-8 /EHsc)
    target_link_libraries(iPhoneMirror.PipelineSwitchProbe PRIVATE
        iPhoneMirror.Core)
    endif()

endif()

install(TARGETS iPhoneMirror.Core
    RUNTIME DESTINATION .
    LIBRARY DESTINATION .
    ARCHIVE DESTINATION lib
)

install(TARGETS iPhoneMirror.UsbConfigurationSwitch RUNTIME DESTINATION .)

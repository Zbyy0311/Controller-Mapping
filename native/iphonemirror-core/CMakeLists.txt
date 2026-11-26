cmake_minimum_required(VERSION 3.24)

cmake_policy(SET CMP0091 NEW)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

project(ControllerMapping.Native LANGUAGES C CXX RC)

include(CTest)

if(NOT WIN32 OR NOT MSVC)
    message(FATAL_ERROR "ControllerMapping.Native requires Windows and MSVC")
endif()

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

option(IPHONEMIRROR_BUILD_TESTS "Build native protocol and policy tests" ${BUILD_TESTING})
option(IPHONEMIRROR_BUILD_DANGEROUS_USB_TOOLS
    "Build tools that can change real USB device state" OFF)

add_subdirectory(src/Core)

set_target_properties(iPhoneMirror.Core PROPERTIES
    OUTPUT_NAME "ControllerMapping.Native"
    PREFIX ""
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/src/Core"
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/src/Core"
    ARCHIVE_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/src/Core"
)

# Multi-config generators normally append a configuration directory. The
# managed build wrapper loads this DLL from buildDir/src/Core for every config.
foreach(config DEBUG RELEASE RELWITHDEBINFO MINSIZEREL)
    set_target_properties(iPhoneMirror.Core PROPERTIES
        RUNTIME_OUTPUT_DIRECTORY_${config} "${CMAKE_BINARY_DIR}/src/Core"
        LIBRARY_OUTPUT_DIRECTORY_${config} "${CMAKE_BINARY_DIR}/src/Core"
        ARCHIVE_OUTPUT_DIRECTORY_${config} "${CMAKE_BINARY_DIR}/src/Core"
    )
endforeach()

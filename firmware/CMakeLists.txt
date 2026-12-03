cmake_minimum_required(VERSION 3.16)

set(PROJECT_VER "0.1.0")
add_definitions(-DFIRMWARE_VERSION="${PROJECT_VER}")

# Windows: keep ninja command lines under the 32767-char limit.
if(WIN32)
    set(CMAKE_NINJA_FORCE_RESPONSE_FILE ON CACHE BOOL "" FORCE)
endif()

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(stackchan-os)

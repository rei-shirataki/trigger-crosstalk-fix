cmake_minimum_required(VERSION 3.16)
project(triggercrosstalkfix CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# https://github.com/ValveSoftware/openvr をクローンして、その headers フォルダを指定する
#   cmake -S . -B build -A x64 -DOPENVR_HEADERS=C:/path/to/openvr/headers
set(OPENVR_HEADERS "" CACHE PATH "openvr/headers (openvr_driver.h があるフォルダ)")
if(NOT EXISTS "${OPENVR_HEADERS}/openvr_driver.h")
  message(FATAL_ERROR "OPENVR_HEADERS に openvr_driver.h があるフォルダを指定してください")
endif()

add_library(driver_triggercrosstalkfix SHARED src/driver.cpp)
target_include_directories(driver_triggercrosstalkfix SYSTEM PRIVATE "${OPENVR_HEADERS}")
set_target_properties(driver_triggercrosstalkfix PROPERTIES PREFIX "")
if(MSVC)
  # ソースは BOM なし UTF-8。指定しないと CP932 として読まれ、日本語の文字列リテラルが壊れる
  # windows.h の min/max マクロが std::filesystem::file_time_type::min() を潰すので NOMINMAX
  target_compile_options(driver_triggercrosstalkfix PRIVATE /utf-8)
  target_compile_definitions(driver_triggercrosstalkfix PRIVATE NOMINMAX)
endif()

# SteamVR が探す配置: <ドライバーのフォルダ>/driver.vrdrivermanifest と bin/win64/driver_<名前>.dll
set(PKG "${CMAKE_BINARY_DIR}/package/triggercrosstalkfix")
add_custom_command(TARGET driver_triggercrosstalkfix POST_BUILD
  COMMAND ${CMAKE_COMMAND} -E make_directory "${PKG}/bin/win64"
  COMMAND ${CMAKE_COMMAND} -E copy "$<TARGET_FILE:driver_triggercrosstalkfix>" "${PKG}/bin/win64/"
  COMMAND ${CMAKE_COMMAND} -E copy "${CMAKE_SOURCE_DIR}/driver.vrdrivermanifest" "${PKG}/")

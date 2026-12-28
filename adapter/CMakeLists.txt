# Unit-test build for the C modules only. The real adapter is built via OpENer's CMake (Task 5).
cmake_minimum_required(VERSION 3.10)
project(vrio_adapter_unit C)
set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS ON)  # GNU extensions: clock_gettime, __atomic builtins
add_compile_options(-Wall -Wextra -Werror)

add_library(vrio_c STATIC app/vrio_conf.c app/vrio_shm.c)
target_include_directories(vrio_c PUBLIC app)
target_link_libraries(vrio_c PUBLIC rt)

enable_testing()
add_executable(vrio_unit_bin tests/test_conf_shm.c)
target_link_libraries(vrio_unit_bin vrio_c)
target_compile_definitions(vrio_unit_bin PRIVATE
  GENERATED_CONF="${CMAKE_CURRENT_SOURCE_DIR}/../generated/eic202-line1/adapter.conf")
add_test(NAME vrio_unit COMMAND vrio_unit_bin)

add_executable(vrio_link_test tests/test_link.c app/vrio_link.c)
target_include_directories(vrio_link_test PRIVATE app)
add_test(NAME vrio_link COMMAND vrio_link_test)

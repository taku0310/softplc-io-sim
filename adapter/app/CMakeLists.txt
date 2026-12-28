# vrio: replaces OpENer's POSIX sample_application/CMakeLists.txt (copied in
# by adapter/build.sh). Builds SAMPLE_APP, which the POSIX port links into the
# OpENer executable, from the virtual Remote IO application.
opener_common_includes()
opener_platform_support("INCLUDES")

if (OPENER_IS_DLR_DEVICE)
  set( SAMPLE_APP_DLR_ONLY_SRC ethlinkcbs.c )
endif()

set( VRIO_APP_SRC vrio_app.c vrio_conf.c vrio_link.c vrio_shm.c )
set_source_files_properties( ${VRIO_APP_SRC} PROPERTIES
  COMPILE_OPTIONS "-Wall;-Wextra" )

add_library(SAMPLE_APP ${VRIO_APP_SRC} ${SAMPLE_APP_DLR_ONLY_SRC})
target_link_libraries( SAMPLE_APP NVDATA rt )

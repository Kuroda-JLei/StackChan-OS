idf_component_register(
    SRCS "SCS.cpp" "SCSerial.cpp" "SCSCL.cpp"
    INCLUDE_DIRS "."
    REQUIRES driver esp_driver_uart esp_timer
)

idf_component_register(
    SRCS "bmi270.cpp" "BMI270_SensorAPI/bmi270.c" "BMI270_SensorAPI/bmi2.c"
    INCLUDE_DIRS "." "BMI270_SensorAPI"
    REQUIRES driver esp_driver_i2c esp_timer
)

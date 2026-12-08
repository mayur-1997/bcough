# This file can be used to set build configuration
# variables.  These variables are defined in a file called 
# "Makefile" that is located next to this one.

# For instructions on how to use this system, see
# https://analogdevicesinc.github.io/msdk/USERGUIDE/#build-system

# **********************************************************

# Add your config here!
SRCS += src/main.c
# ============================================================
# Include Paths
# ============================================================
IPATH += src
IPATH += $(MAXIM_PATH)/Libraries/CMSIS/Include
IPATH += $(MAXIM_PATH)/Libraries/CMSIS/DSP/Include
IPATH += $(MAXIM_PATH)/Libraries/CMSIS/Device/Maxim/MAX78000/Include

# ============================================================
# Include CMSIS-DSP source files
# ============================================================
VPATH += $(MAXIM_PATH)/Libraries/CMSIS/DSP/Source/CommonTables
VPATH += $(MAXIM_PATH)/Libraries/CMSIS/DSP/Source/FastMathFunctions
VPATH += $(MAXIM_PATH)/Libraries/CMSIS/DSP/Source/TransformFunctions

SRCS += $(wildcard $(MAXIM_PATH)/Libraries/CMSIS/DSP/Source/CommonTables/*.c)
SRCS += $(wildcard $(MAXIM_PATH)/Libraries/CMSIS/DSP/Source/FastMathFunctions/*.c)
SRCS += $(wildcard $(MAXIM_PATH)/Libraries/CMSIS/DSP/Source/TransformFunctions/*.c)

"""
This module realizes communication with Digilent Test & Measurement devices
"""
 
from WF_SDK import device, scope, tools, error
import matplotlib.pyplot as plt
from time import sleep
import serial
import pandas



device_data = device.open()

# initialize the scope with default settings
scope.open(device_data)

# set up triggering on scope channel 1
#scope.trigger(device_data, enable=True, source=scope.trigger_source.analog, channel=1, level=2)

sleep(1)    # wait 1 second

scope.measure(device_data, channel = 1)

# record data with the scopeon channel 1
buffer = scope.record(device_data, channel=1)

# limit displayed data size
# length = len(buffer)
# if length > 200000:
#     length = 200000
# buffer = buffer[0:length]

# generate buffer for time moments
time = []
for index in range(len(buffer)):
    time.append(index * 1e03 / scope.data.sampling_frequency)   # convert time to ms

d = {'time (ms)': time, 'voltages': buffer}
df = pandas.DataFrame(data = d)
# plot
plt.plot(time, buffer)
plt.xlabel("time [ms]")
plt.ylabel("voltage [V]")
plt.show()
print(df)

device.close(device_data)


#time = buffer / sampling frequency, change in def open() in scope
#!/bin/sh
set -e
rmmod pwm_ir_tx 2>/dev/null || true
if [ ! -d /sys/class/pwm/pwmchip0/pwm0 ]; then
  echo 0 > /sys/class/pwm/pwmchip0/export
  sleep 0.2
fi
echo 26316 > /sys/class/pwm/pwmchip0/pwm0/period
echo 0 > /sys/class/pwm/pwmchip0/pwm0/duty_cycle
echo 1 > /sys/class/pwm/pwmchip0/pwm0/enable
chgrp video /sys/class/pwm/pwmchip0/pwm0/period /sys/class/pwm/pwmchip0/pwm0/duty_cycle /sys/class/pwm/pwmchip0/pwm0/enable
chmod 664 /sys/class/pwm/pwmchip0/pwm0/period /sys/class/pwm/pwmchip0/pwm0/duty_cycle /sys/class/pwm/pwmchip0/pwm0/enable

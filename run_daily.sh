#!/bin/bash
export PATH="$HOME/.local/bin:$HOME/.toolbox/bin:/home/linuxbrew/.linuxbrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
cd /local/home/shoobham/hiring-finder
if ! pgrep -f "reaction_poller.py --daemon --tag hiring" >/dev/null; then
    setsid nohup python3 reaction_poller.py --daemon --tag hiring </dev/null >>/tmp/hiring_poller.log 2>&1 &
fi
python3 daily_run.py >> /tmp/hiring_daily.log 2>&1

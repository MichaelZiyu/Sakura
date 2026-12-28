"""Time notifications carry facts, never a simulated user message."""


def expired(expectation):
    ticks = expectation["duration"]
    return (f"期待到期：{expectation['description']}。已等待 {ticks} Tick（{ticks / 60:g} 秒），"
            "期间没有收到外部输入。请自行决定如何处理，可以沉默或重新等待。")


def autonomous(seconds):
    return f"已经空闲 {seconds:g} 秒。请自行决定做什么，也可以沉默。"

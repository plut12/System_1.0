"""根据上下文窗口、输出额度和预留量计算可用输入预算，统一配置与请求的计算口径。"""
CONTEXT_SAFETY_TOKENS = 1024
MIN_INPUT_TOKENS = 256


# 从模型上下文窗口中扣除输出额度和固定安全余量，返回可供输入使用的 token 数。
def available_input_tokens(window: int, output: int) -> int:
    return window - output - CONTEXT_SAFETY_TOKENS

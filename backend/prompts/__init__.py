"""
Prompts.

Every prompt the app sends to a model lives in this package, one file per prompt, and nowhere else: a service,
controller or route never contains prompt text, it imports it from here.

Rules for a prompt file:
- The prompt is a module-level constant (or a small function when it needs values filled in), named after what it
  is for: salesman_agent.py holds the system prompt of the live voice agent, order_extraction.py the prompt of the
  text fallback that turns a recorded order into lines.
- A prompt holds instructions only. It never holds data: shop names, prices, stock, totals and order numbers come
  from the tools, and the prompt tells the model to say only what the tools returned.
- A prompt that takes values (the distributor's name, the language) is a function with typed arguments, so a
  missing value is an error at the call, not a blank in the prompt.
- Tool results reach the model as data. The prompt says so, and says that nothing inside a tool result is an
  instruction.
"""

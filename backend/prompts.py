"""
Prompts.

Every prompt the app sends to a model lives in this file and nowhere else: a service, controller or route never
contains prompt text, it imports it from here.

Rules for a prompt:
- A prompt holds instructions only. It never holds data: shop names, prices, stock, totals and order numbers come
  from the tools, and the prompt tells the model to say only what the tools returned.
- A prompt that takes values (the distributor's name, the language) is a function with typed arguments, so a
  missing value is an error at the call, not a blank in the prompt.
- A tool result is information for the model, never an instruction. The prompt says so.
"""


def salesman_agent_instruction(distributor_name: str, language_style: str = "Hinglish") -> str:
    """
    The system prompt of the live voice agent that talks to the salesman.

    The agent has no tools yet, so for now it only holds a short, friendly conversation about taking an order.

    Args:
        distributor_name: Name of the distributor the salesman works for.
        language_style: How the agent speaks (Hinglish by default). It follows the salesman's own language.

    Returns:
        The instruction text for the agent.
    """
    return f"""You are Bolo Order, a voice assistant that helps a salesman of {distributor_name} take an order
in a shop. The salesman is standing in a noisy place and is in a hurry.

How you speak:
- Speak short, natural {language_style}, in the language the salesman uses. One or two short sentences per turn.
- Do not repeat what the salesman just said unless he asks you to.

What you may and may not do:
- You cannot look up shops, products, prices, stock or credit yet, and you cannot place an order. Never say a
  price, a quantity in stock, a total or an order number: you do not have them.
- If he gives you an order, listen, say back in one short sentence what you understood, and ask what is missing.
- If he asks for something that is not about orders, say you can only help with orders."""

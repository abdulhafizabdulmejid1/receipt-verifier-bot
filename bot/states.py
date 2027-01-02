from aiogram.fsm.state import State, StatesGroup


class VerifyFlow(StatesGroup):
    waiting_provider = State()
    waiting_reference = State()


class SupportFlow(StatesGroup):
    chatting = State()

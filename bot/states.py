from aiogram.fsm.state import State, StatesGroup


class VerifyFlow(StatesGroup):
    waiting_provider = State()
    waiting_reference = State()
    waiting_extra = State()


class SettingsFlow(StatesGroup):
    waiting_expected_amount = State()
    waiting_expected_receiver = State()


class SupportFlow(StatesGroup):
    chatting = State()

from aiogram.fsm.state import State, StatesGroup


class StarsFlow(StatesGroup):
    custom_amount = State()
    recipient = State()
    confirm = State()


class CatalogFlow(StatesGroup):
    search = State()


class AccountBuy(StatesGroup):
    confirm = State()


class PromoFlow(StatesGroup):
    code = State()


class AddProduct(StatesGroup):
    title = State()
    country = State()
    region = State()
    category = State()
    characteristics = State()
    description = State()
    price = State()
    confirm = State()


class EditPrice(StatesGroup):
    price = State()


class NewPromo(StatesGroup):
    code = State()
    discount = State()
    max_uses = State()
    days = State()


class FindUser(StatesGroup):
    tg_id = State()


class BroadcastFlow(StatesGroup):
    content = State()
    confirm = State()


class ReviewFlow(StatesGroup):
    text = State()


class BanFlow(StatesGroup):
    tg_id = State()
    reason = State()
    search = State()


class ManualPayFlow(StatesGroup):
    details = State()


class RejectFlow(StatesGroup):
    reason = State()


class GiftFlow(StatesGroup):
    recipient = State()
    confirm = State()


class GiftAdminFlow(StatesGroup):
    emoji = State()
    title = State()
    stars = State()
    price = State()
    edit_value = State()


class ReceiptFlow(StatesGroup):
    waiting = State()


class CryptoFlow(StatesGroup):
    address = State()
    amount = State()
    comment = State()
    preview = State()


class CryptoAdminFlow(StatesGroup):
    message = State()

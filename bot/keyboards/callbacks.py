from aiogram.filters.callback_data import CallbackData


class MenuCB(CallbackData, prefix="m"):
    section: str


class StarsCB(CallbackData, prefix="st"):
    action: str
    value: int = 0


class CatalogCB(CallbackData, prefix="cat"):
    action: str  # list | view | buy | countries | search | reset
    country: str = ""
    page: int = 0
    product_id: int = 0


class OrderCB(CallbackData, prefix="o"):
    action: str  # view | pay | paid | check | cancel | list
    order_id: int = 0
    provider: str = ""
    page: int = 0


class AdminCB(CallbackData, prefix="a"):
    section: str
    page: int = 0
    item_id: int = 0


class AdminOrderCB(CallbackData, prefix="ao"):
    action: str  # confirm | reject | deliver | view
    order_id: int


class ConfirmCB(CallbackData, prefix="cf"):
    action: str
    ok: bool


class ReviewCB(CallbackData, prefix="rv"):
    action: str  # list | start | rate | skip
    order_id: int = 0
    value: int = 0
    page: int = 0


class AdminReviewCB(CallbackData, prefix="ar"):
    action: str  # list | view | approve | hide | delete
    review_id: int = 0
    status: str = "pending"
    page: int = 0


class BanCB(CallbackData, prefix="bn"):
    action: str  # menu | list | view | new | dur | unban | search
    tg_id: int = 0
    page: int = 0
    dur: str = ""


class GiftCB(CallbackData, prefix="g"):
    action: str  # list | view | pick | self | confirm
    gift_id: int = 0


class AdminGiftCB(CallbackData, prefix="ag"):
    action: str  # list | view | new | toggle | edit | orders
    gift_id: int = 0
    field: str = ""
    page: int = 0


class BroadcastCB(CallbackData, prefix="bc"):
    action: str  # start | cancel | stop | history
    broadcast_id: int = 0


class CryptoCB(CallbackData, prefix="cr"):
    action: str  # home | cur | net | plat | comment | preview | edit | editf | confirm | cancel
    value: str = ""


class AdminCryptoCB(CallbackData, prefix="acr"):
    action: str  # list | view | accept | reject | complete | contact
    request_id: int = 0
    tab: str = "new"
    page: int = 0

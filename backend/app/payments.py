"""Payment adapter boundary. This release exposes simulation only."""
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class PaymentResult:
    provider: str
    status: str
    real_money: bool = False


class PaymentProvider(Protocol):
    name: str

    def confirm(self, order_id: str, amount_cents: int) -> PaymentResult: ...

    def refund(self, order_id: str, amount_cents: int) -> PaymentResult: ...


class SimulatedPaymentProvider:
    name = "simulated"

    def confirm(self, order_id: str, amount_cents: int) -> PaymentResult:
        return PaymentResult(self.name, "simulated_paid")

    def refund(self, order_id: str, amount_cents: int) -> PaymentResult:
        return PaymentResult(self.name, "simulated_refunded")

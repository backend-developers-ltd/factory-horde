"""The facilitator's boundary to the chain.

Application code depends on `ChainContact`, obtained from `providers.chain_contact()`; only the implementations
know Pylon.
"""

from abc import ABC, abstractmethod

from .values import SubnetRead


class ChainReadError(Exception):
    """The chain could not be read; nothing was learned."""


class ChainContact(ABC):
    @abstractmethod
    def read_subnet(self) -> SubnetRead:
        """Read the subnet's latest neurons, with the followed mechanism's incentive, and its commitments.

        Raises `ChainReadError` when either cannot be read.
        """

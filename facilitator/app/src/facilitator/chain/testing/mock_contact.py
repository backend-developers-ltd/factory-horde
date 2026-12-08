"""A `ChainContact` for tests, configured in domain terms and counting its reads."""

from dataclasses import dataclass

from ..contact import ChainContact, ChainReadError
from ..values import SubnetRead


@dataclass
class MockChainContact(ChainContact):
    """The chain as tests describe it: `subnet` is what the next reads return, or the error they raise."""

    subnet: SubnetRead | ChainReadError = ChainReadError("MockChainContact has no subnet read set")
    reads: int = 0

    def set_subnet(self, subnet: SubnetRead | ChainReadError) -> None:
        self.subnet = subnet

    def read_subnet(self) -> SubnetRead:
        self.reads += 1
        if isinstance(self.subnet, ChainReadError):
            raise self.subnet
        return self.subnet

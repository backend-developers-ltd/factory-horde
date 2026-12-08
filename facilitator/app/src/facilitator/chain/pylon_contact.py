"""`ChainContact` over Pylon's open-access API, the way the validator and the miners reach the chain."""

from pylon_client.artanis import BasePylonException, Config, MechanismId, NetUid, PylonClient, PylonTimeout
from tenacity import Retrying, stop_after_attempt

from .contact import ChainContact, ChainReadError
from .values import SubnetRead

# each request is tried once, so one read waits at most two requests' timeouts; the next sync tries again
TIMEOUT = PylonTimeout(connect=3, read=5, write=3, pool=3)


class PylonChainContact(ChainContact):
    def __init__(
        self, address: str, token: str, netuid: int, mechanism_id: int, timeout: PylonTimeout = TIMEOUT
    ) -> None:
        self._config = Config(
            address=address,
            open_access_token=token,
            timeout=timeout,
            retry=Retrying(stop=stop_after_attempt(1), reraise=True),
        )
        self._netuid = NetUid(netuid)
        self._mechanism_id = MechanismId(mechanism_id)

    def read_subnet(self) -> SubnetRead:
        try:
            with PylonClient(self._config) as client:
                neurons = client.v1.open_access.get_latest_neurons(self._netuid, mechanism_id=self._mechanism_id)
                commitments = client.v1.open_access.get_commitments(self._netuid)
        except BasePylonException as error:
            raise ChainReadError(f"Pylon did not answer: {error!r}") from error
        return SubnetRead(
            block=int(commitments.block.number),
            incentives={str(hotkey): float(neuron.incentive) for hotkey, neuron in neurons.neurons.items()},
            commitments={str(hotkey): str(commitment) for hotkey, commitment in commitments.commitments.items()},
        )

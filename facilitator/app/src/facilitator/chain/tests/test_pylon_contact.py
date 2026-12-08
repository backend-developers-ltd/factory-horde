"""`PylonChainContact` against a Pylon stand-in served in this process, answering with Pylon's own models."""

import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pylon_client.artanis import PylonTimeout
from pylon_client.artanis.v1 import AxonInfo, Block, GetCommitmentsResponse, GetNeuronsResponse, Neuron, Stakes

from facilitator.chain.contact import ChainReadError
from facilitator.chain.pylon_contact import PylonChainContact
from facilitator.chain.values import SubnetRead

TOKEN = "test-open-access-token"
ALICE = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
BOB = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
CHARLIE = "5FLSigC9HGRKVhB9FiEo4Y3koPsNmBmLJbpXg2mp1hXcS59Y"
NEURONS_BLOCK = Block(number=1_234_566, hash="0x" + "a1" * 32)
COMMITMENTS_BLOCK = Block(number=1_234_567, hash="0x" + "b2" * 32)
ALICE_COMMITMENT = "0x" + b"<F:ghcr.io/owner/fh-miner-oneshot@q6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6s><M:A3>".hex()
CHARLIE_COMMITMENT = "0x" + b"<M:A3>".hex()


def neuron(uid: int, hotkey: str, incentive: float) -> Neuron:
    return Neuron(
        uid=uid,
        coldkey="5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy",
        hotkey=hotkey,
        active=True,
        axon_info=AxonInfo(ip="192.0.2.10", port=8091, protocol=4),
        stake=0.0,
        rank=0.0,
        emission=0.0,
        incentive=incentive,
        consensus=0.0,
        trust=0.0,
        validator_trust=0.0,
        dividends=0.0,
        last_update=1_234_000,
        validator_permit=False,
        pruning_score=0,
        stakes=Stakes(alpha=0.0, tao=0.0, total=0.0),
    )


NEURONS = GetNeuronsResponse(
    block=NEURONS_BLOCK,
    mechanism_id=1,
    neurons={ALICE: neuron(0, ALICE, 0.75), BOB: neuron(1, BOB, 0.0)},
)
COMMITMENTS = GetCommitmentsResponse(
    block=COMMITMENTS_BLOCK, commitments={ALICE: ALICE_COMMITMENT, CHARLIE: CHARLIE_COMMITMENT}
)
ROUTES = {
    "/api/v1/subnet/12/block/latest/neurons?mechanism_id=1": NEURONS,
    "/api/v1/subnet/12/block/latest/commitments": COMMITMENTS,
}


@dataclass
class PylonStandIn:
    """Answers the open-access reads of subnet 12, mechanism 1, for the bearer of TOKEN."""

    status: int = 200
    delay: float = 0.0
    requests: list[tuple[str, str | None]] = field(default_factory=list)


@pytest.fixture
def pylon() -> Iterator[tuple[PylonStandIn, str]]:
    stand_in = PylonStandIn()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            stand_in.requests.append((self.path, self.headers.get("Authorization")))
            time.sleep(stand_in.delay)
            response = ROUTES.get(self.path)
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                status, body = 401, {"detail": "Unauthorized"}
            elif response is None:
                status, body = 404, {"detail": "Not found"}
            elif stand_in.status != 200:
                status, body = stand_in.status, {"detail": "Subtensor is unreachable"}
            else:
                status, body = 200, response.model_dump(mode="json")
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield stand_in, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def contact(address: str, token: str = TOKEN) -> PylonChainContact:
    return PylonChainContact(
        address, token, netuid=12, mechanism_id=1, timeout=PylonTimeout(connect=1, read=0.5, write=1, pool=1)
    )


def test_a_read_returns_every_registered_hotkeys_incentive_and_every_commitment_at_the_commitments_block(pylon):
    stand_in, address = pylon

    read = contact(address).read_subnet()

    assert read == SubnetRead(
        block=1_234_567,
        incentives={ALICE: 0.75, BOB: 0.0},
        commitments={ALICE: ALICE_COMMITMENT, CHARLIE: CHARLIE_COMMITMENT},
    )
    assert stand_in.requests == [
        ("/api/v1/subnet/12/block/latest/neurons?mechanism_id=1", f"Bearer {TOKEN}"),
        ("/api/v1/subnet/12/block/latest/commitments", f"Bearer {TOKEN}"),
    ]


def test_a_refused_token_is_a_failed_read(pylon):
    stand_in, address = pylon

    with pytest.raises(ChainReadError):
        contact(address, token="wrong-token").read_subnet()

    assert len(stand_in.requests) == 1


def test_a_pylon_failure_is_a_failed_read_tried_once(pylon):
    stand_in, address = pylon
    stand_in.status = 502

    with pytest.raises(ChainReadError):
        contact(address).read_subnet()

    assert len(stand_in.requests) == 1


def test_a_pylon_that_does_not_answer_in_time_is_a_failed_read(pylon):
    stand_in, address = pylon
    stand_in.delay = 2.0
    started = time.monotonic()

    with pytest.raises(ChainReadError):
        contact(address).read_subnet()

    assert (len(stand_in.requests), time.monotonic() - started < 1.5) == (1, True)


def test_an_unreachable_pylon_is_a_failed_read():
    with pytest.raises(ChainReadError):
        contact("http://127.0.0.1:9").read_subnet()

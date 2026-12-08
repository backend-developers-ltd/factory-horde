import { useState } from "react";
import type { ChainFactory, ChainStatus } from "../api/types";
import { factoryStateText, formatAgo, formatBlock, formatIncentive, shortHotkey, shortImage } from "../domain/factory";
import { useChain } from "../state/queries";
import { classNames } from "../ui/classNames";
import { Dialog } from "../ui/Dialog";
import { CHAIN_LABELS, type Chain } from "./chain";
import "./ChainFactories.css";

/**
 * The factory serving the page, next to the chain badge, with the chain's other factories behind a click.
 *
 * Shows nothing until the chain has been read, and nothing when that read fails.
 */
export function ChainFactories({ chain }: { chain: Chain }) {
  const { data, dataUpdatedAt } = useChain();
  const [open, setOpen] = useState(false);
  if (data === undefined) {
    return null;
  }
  const inUse = data.factories.find((factory) => factory.state === "in_use");
  const label = CHAIN_LABELS[chain];
  return (
    <>
      <button
        type="button"
        className="factory-line"
        aria-haspopup="dialog"
        onClick={() => {
          setOpen(true);
        }}
      >
        {/* The spaces between the parts give the accessible name; the flex gap shows them. */}
        <span className="factory-line__context">SN{data.netuid} ·</span>{" "}
        {inUse ? (
          <>
            <span className="factory-line__context">factory</span>{" "}
            <span className="factory-line__hotkey">{shortHotkey(inUse.miner_hotkey)}</span>
          </>
        ) : (
          <span>no factory</span>
        )}
        <span className="factory-line__caret" aria-hidden="true">
          ▾
        </span>
      </button>
      <Dialog
        open={open}
        title={`Factories on ${label}`}
        onClose={() => {
          setOpen(false);
        }}
        wide
        initialFocus="title"
      >
        <div className="dialog__body">
          <p className="chain-factories__read">
            {label} · subnet {data.netuid} · {readText(data, dataUpdatedAt)}
          </p>
          {data.factories.length === 0 ? (
            <p className="muted">No factories read yet.</p>
          ) : (
            <FactoryTable factories={data.factories} />
          )}
        </div>
        <div className="dialog__actions">
          <button
            type="button"
            className="button button--outline"
            onClick={() => {
              setOpen(false);
            }}
          >
            Close
          </button>
        </div>
      </Dialog>
    </>
  );
}

function FactoryTable({ factories }: { factories: ChainFactory[] }) {
  return (
    <table className="chain-factories">
      <caption className="visually-hidden">Factories, best first</caption>
      <thead>
        <tr>
          <th scope="col" className="label">
            Miner
          </th>
          <th scope="col" className="label">
            Image
          </th>
          <th scope="col" className="label chain-factories__number">
            Incentive
          </th>
          <th scope="col" className="label">
            State
          </th>
        </tr>
      </thead>
      <tbody>
        {factories.map((factory) => {
          const inUse = factory.state === "in_use";
          return (
            <tr
              key={`${factory.miner_hotkey} ${factory.image}`}
              className={classNames("chain-factories__row", inUse && "chain-factories__row--in-use")}
            >
              <td className="chain-factories__hotkey" title={factory.miner_hotkey}>
                <span className="chain-factories__marker" aria-hidden="true">
                  {inUse ? "★" : ""}
                </span>
                {shortHotkey(factory.miner_hotkey)}
              </td>
              <td className="chain-factories__image" title={factory.image}>
                {shortImage(factory.image)}
              </td>
              <td className="chain-factories__number">{formatIncentive(factory.incentive)}</td>
              <td>{factoryStateText(factory.state)}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

/** When the chain was read: `block 1 234 567, 2 min ago`, measured from when this client received the answer. */
function readText(status: ChainStatus, receivedAt: number): string {
  if (status.block === null || status.read_at === null) {
    return "not read yet";
  }
  return `block ${formatBlock(status.block)}, ${formatAgo(status.read_at, receivedAt)}`;
}

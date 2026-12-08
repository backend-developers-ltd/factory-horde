interface FactoryTagsProps {
  /** The miner won the round; omitted where the round is not shown. */
  winner?: boolean;
  /** The miner took part with the factory that is in use now. */
  inUse: boolean;
  /** The miner's factory is a new version since its previous shown round. */
  newVersion: boolean;
}

/**
 * Marks a scored factory as its round's winner, as the one in use (with a star, as in the header's list) and as a new
 * version.
 */
export function FactoryTags({ winner = false, inUse, newVersion }: FactoryTagsProps) {
  return (
    <>
      {winner && <span className="subnet-tag subnet-tag--winner">Winner</span>}
      {inUse && (
        <span className="subnet-tag subnet-tag--in-use">
          <span aria-hidden="true">★ </span>In use
        </span>
      )}
      {newVersion && <span className="subnet-tag">New version</span>}
    </>
  );
}

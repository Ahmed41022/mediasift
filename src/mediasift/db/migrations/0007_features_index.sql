-- The index of feature values, only for what is looked up by value, and complete for that.
--
-- The index of 0001 held a second copy of every feature: pictures, videos and sounds together
-- far more than the exact hashes, which are the only values that equal ones are looked for
-- (FeaturesRepo.iter_groups). For those it lacked the columns that say whether a value still
-- counts, so each of them was read again from a random place in the table. The new index holds
-- both hashes and those columns. The pages of the old one are free for later use.

DROP INDEX features_value;

CREATE INDEX features_content
  ON features (feature, value, file_id, version, status, src_size, src_mtime_ns)
  WHERE feature IN ('partial', 'full');

# Categories for the inventory

The inventory (`node cli.js [--file <path>] <command> ...`, stored in a JSON
file) has no way to group items. Add categories:

1. `add <sku> <name> <qty> <price> --category <name>`: the category is
   optional and comes after the four arguments. A category name is trimmed
   and lowercased everywhere it's given. An empty one is an error.
2. `list` prints a fifth column, the item's category, or `-` for none.
   `list --category <name>` prints only that category's items, and
   `list --category -` only the items without one.
3. `report` prints one line per category before its three total lines:
   `category<TAB><name><TAB><items><TAB><units><TAB><value>`, sorted by name,
   then the same line with `-` as the name for the items without a category,
   if there are any. Value has two decimals, like the totals. The three
   total lines stay as they are, last.
4. The store file goes to version 2, where an item may have a `category`. A
   version 1 file still loads, and the next save writes version 2. A file
   with any other version makes every command exit with status 2 and a
   message on stderr, and stays as it is.
5. A new command, `recategorize <old> <new>`, moves every item in `<old>` to
   `<new>` (`-` means no category on either side), prints `moved <n>`, and
   exits with status 1 if `<old>` has no items.

Errors in what was typed exit with status 1 and a message on stderr, as now.
Keep everything else as it is, and add tests to `inventory.test.js`.
`node --test` runs them.

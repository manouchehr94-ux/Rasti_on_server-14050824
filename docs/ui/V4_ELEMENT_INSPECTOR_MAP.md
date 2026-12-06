# V4 element Inspector map

The [reference HTML](RastiSi-Universal-Design-Studio-Final-V4.html) defines the 29 types under `ELEMENT_CATALOG` and the controls under `renderInspector`. Every row includes the shared layer name, geometry, appearance and breakpoint controls where applicable. The layout controls include display mode, tracks, alignment, direction, wrap and gaps. Child position and sizing depend on the parent layout.

Chromium opens all 29 Inspectors from Layers after reload. The table records the type-specific control family and the strongest focused assertion available from that scenario. See the [parity matrix](V4_FUNCTIONAL_PARITY_MATRIX.md) for other scenarios and the [visual mismatch ledger](STUDIO_V4_MISMATCH_LEDGER.md) for paired captures.

| Reference type | Type-specific Inspector mapping | Evidence from the 29-type scenario |
| --- | --- | --- |
| Container | Layout and inherited or explicit product binding | Layer name and empty binding default |
| Frame | Free positioning, layout and product binding | Layer name and empty binding default |
| Group | Layout, binding and Ungroup for an eligible group | Layer name and empty binding default |
| Section | Layout and product binding | Layer name and empty binding default |
| Divider | Shared appearance and geometry | Layer name and no product binding |
| Spacer | Shared geometry | Layer name and no product binding |
| Shape | Shared appearance and geometry | Layer name and no product binding |
| Heading | Text, plus R4 heading level | Heading level available |
| Text | Multiline text content | Textarea default, multiline save and rendering after reopen |
| Image | Local upload, plus R4 store media, alternative text and fit | Store media control available |
| Icon | Icon choice, plus R4 size and accessibility label | Label survives save and reopen and names the rendered image |
| Logo | Display text and internal link | Text control available |
| Link | Display text, internal page or URL, target and accompanying icon | Link address available |
| Social Link | Link controls and platform choice | Accompanying icon available |
| Button | Display text and link | Link address available |
| Menu | Child layout and product binding | Layer name and empty binding default |
| Menu Item | Display text, internal page or URL, target and accompanying icon | Accompanying icon available |
| Search | Shared controls and R4 search placeholder | Placeholder control available |
| Account | Shared controls and R4 display label | Display label available |
| Cart | Shared controls and R4 display label | Display label available |
| Product Image | Product binding and R4 image fit | Fit control available and product ID saved |
| Product Title | Product binding | Product ID saved and title rendered on reopen |
| Product Price | Product binding | Product ID saved |
| Product Old Price | Product binding | Product ID saved |
| Product Discount | Product binding | Product ID saved |
| Product Stock | Product binding | Product ID saved |
| Product Variants | Product binding | Product ID saved |
| Add to Cart | Product binding and R4 button text | Product ID and custom text persist, clearing restores the default, Undo and Redo update the canvas |
| Wishlist | Product binding | Product ID saved |

Input types and defaults, conditional fields, rejection, responsive overrides, undo and redo, and published rendering need explicit assertions for each applicable property. The prototype uses an indexed product slot. R4 uses an authorized catalogue ID with inheritance when the field is empty. The binding test covers nine independently stored node values.

---
name: Cockpit
description: Ten Claude sessions, one drawer.
colors:
  oak-deep: "#2e1b0e"
  oak: "#5a341b"
  card: "#f1e8d4"
  card-edge: "#d8c9a8"
  ink: "#1f2a44"
  ink-soft: "#4a5268"
  stamp-red: "#b3271f"
  brass: "#c9a227"
  brass-ink: "#2a1a0c"
  tape-orange: "#e0661c"
  pass-green: "#2f6b48"
  cream-on-oak: "#efe3c8"
  cream-soft: "#dccbaa"
typography:
  display:
    fontFamily: "Young Serif, Georgia, serif"
    fontSize: "clamp(2.6rem, 5.6vw, 4.9rem)"
    fontWeight: 400
    lineHeight: 1.02
    letterSpacing: "-0.02em"
  headline:
    fontFamily: "Young Serif, Georgia, serif"
    fontSize: "clamp(2rem, 3.6vw, 3rem)"
    fontWeight: 400
    lineHeight: 1.1
  body:
    fontFamily: "Literata, Georgia, serif"
    fontSize: "1.125rem"
    fontWeight: 400
    lineHeight: 1.6
  typed:
    fontFamily: "Courier Prime, Courier New, monospace"
    fontSize: "1rem"
    fontWeight: 400
    lineHeight: 1.55
  tab-label:
    fontFamily: "Courier Prime, Courier New, monospace"
    fontSize: "0.85rem"
    fontWeight: 700
    letterSpacing: "0.16em"
rounded:
  card: "3px"
  tab: "5px"
  drawer: "14px"
components:
  index-card:
    backgroundColor: "{colors.card}"
    textColor: "{colors.ink}"
    typography: "{typography.typed}"
    rounded: "{rounded.card}"
    padding: "1.15rem 1.4rem 1.25rem"
  guide-tab:
    backgroundColor: "{colors.card}"
    textColor: "{colors.stamp-red}"
    typography: "{typography.tab-label}"
    rounded: "{rounded.tab}"
  label-plate:
    backgroundColor: "{colors.brass}"
    textColor: "{colors.brass-ink}"
  copy-button:
    textColor: "{colors.ink}"
    rounded: "{rounded.card}"
  copy-button-done:
    backgroundColor: "{colors.pass-green}"
    textColor: "{colors.card}"
---

# Design

## Overview

The page is an open library card drawer. Each change is a typed 3x5 card that cross-references its worktree, Claude session, PR and ticket. The card that needs you is pulled up, stamped YOUR TURN and flagged with orange tape. The voice is plain and factual, matching PRODUCT.md. The site lives in `site/`.

## Colors

Oak browns are the ground and drawer. Cream cards carry all dense content. Stamp red is the one loud colour: card top rules, guide tabs, links on cards, the YOUR TURN stamp, failing state. Pass green marks passing state and the copied button only. Brass is reserved for the label plate. Tape orange marks where you stopped, once per view.

## Typography

Young Serif sets headlines on oak and card titles. Literata sets running prose. Courier Prime is the typewriter on the cards: branch names, PR numbers, commands, tab labels. It never sets prose outside a card or caption.

## Layout

Single column, max 1240px. Sections are spaced `clamp(4rem, 9vw, 7.5rem)` apart. Guide cards stack full width with their tabs staggered left, centre and right, as divider cards are in a real drawer. Below 900px every grid collapses to one column and tabs align left.

## Elevation & Depth

Cards cast one soft drop shadow, plus a 1px edge line under them. The pulled-up card has the deepest shadow. Cards behind it overlap, so only their header and red rule show. The drawer has one wide shadow and no bevels.

## Components

- **Index card:** cream, red rule under a bold typed header, optional `see also` line.
- **Guide card:** an index card with a tab above it. The install card's tab reads START HERE.
- **Stamp:** a rotated red outlined label in Young Serif. Only one per view.
- **Empty slot:** a dashed outline in the drawer for an idle slot.
- **Copy button:** an outlined typed label that fills green when copied.

## Do's and Don'ts

- Do put real product data on cards. Label demo cards as made up.
- Do keep one authored motion: cards file in, the hot card pulls up, the stamp lands. Respect `prefers-reduced-motion`.
- Don't fake materials with CSS bevels or gradients on the plate or the drawer.
- Don't use the typewriter face as decoration outside cards.
- Don't add a second stamp or flag to one view.

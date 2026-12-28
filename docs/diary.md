# Diary

The diary is the home page: a new observation on top, then saved observations newest
first. An observation has a date, an optional title, a note, photos or both, plus optional
links to plantings, growing areas, crops and varieties. Shared behavior — saving,
retries, unsaved writing and photo limits — is in [Getting started](getting-started.md).

![The diary: the inline composer above saved observations with photos and links](images/diary.webp)

## Writing an observation

- **Date** defaults to today in the garden's timezone and can be changed.
- **Title** is optional, up to 200 characters. It appears beneath the date on cards and
  observation pages. Leave it blank to use the date as the heading.
- **Note** is free text. An observation needs a note or at least one photo, even when it
  has a title.
- **Add photos** attaches photos to the observation; **Add tags** links it to a planting,
  growing area, crop or variety.
- **Link to a planting** optionally performs one or more planting actions in the same save; see
  [Planting actions while writing](#planting-actions-while-writing).
- **Show in calendar** adds the observation to the [calendar](calendar.md#what-appears);
  it is off by default, because planting events already appear there.
- **Save observation** confirms the save, clears the composer and refreshes the list with
  the current filters. A failed save keeps the draft and selected photos.

A note grows with its content where the browser supports it and scrolls for long text.
On phones, full forms keep their save actions visible while scrolling.

## Tags and links

**Add tags** opens a searchable picker with expandable groups and counts for **Plantings**,
**Growing areas**, **Crops** and **Varieties**. Choose one type to scope browsing, or
**All**. Selections appear as removable chips and stay visible across filters and closed
groups. **Done** or Escape closes the picker and returns focus to the button.

- A planting is grouped by its area, with the observation's year first and older years
  under **Other years**. Search matches planting crop, variety, area path, label and year.
- Growing areas show their full parent path; varieties are grouped by crop.
- Linking a planting also makes its crop, variety, assigned area and ancestor areas match
  diary filters; a linked variety contributes its crop. These derived matches follow the
  record's current relationships and area nesting, so moving a planting or reparenting an
  area also changes how past observations filter. No hidden tags or location snapshots are
  created.
- Changing the observation date re-ranks planting suggestions but never restricts what can
  be linked or changes a selection.
- Each record can be linked once. Catalog links must target active records; existing links
  to archived records stay visible and can be removed. Ended plantings stay available.

## Finding observations

**Search and filters** starts collapsed above the list. Search matches titles and notes;
year, area, crop, variety and planting filters combine, and paging keeps them.

- A planting filter also matches its crop, variety and area. An area filter includes child
  areas. Results are deduplicated.
- Search matches literal substrings after Unicode normalization and casefolding.
  Diacritics and internal whitespace are significant.
- With JavaScript, search applies after a short pause or Enter, other filters apply on
  change, chips remove single filters, and Back restores the filter URL and results. A
  failed request keeps the current results and offers **Retry**. Filtering never clears an
  unfinished entry or its selected photos.
- Without JavaScript, open the filter disclosure and submit the form.

Cards show the date, optional title, author, note, photos with captions and links.
Observation pages show compact previews; select one to open the larger image. When an
observation has no photos of its own, cards and observation pages instead show the photos
of its linked plantings, their varieties and directly linked varieties, merged without
duplicates. The observation's own photos always win when it has any, and borrowed images
carry no photo edit or delete actions on the observation page.

## Planting actions while writing

**Link to a planting** starts collapsed. Choose one action per block:

- **Start a new planting** needs a crop, or derives it from the selected variety. Variety
  and area are optional. It defaults to Ongoing with the observation's date as the actual
  start date, and the initial status, label, quantity, lifespan, end year, categories,
  notes, evaluation and planting photos stay editable. **First event** records the event
  that starts the planting in the same save: choose its type, dates and note, or leave it
  as **No first event**. The observation date is the default actual date, and the
  observation is linked to the event it records.
- **Add an event** records one event for each selected planting, so one save can cover
  several plantings at once. Select the plantings; the picker shows crop, variety, area,
  year, status and batch, and any planting in any status and year is accepted. One event
  type, one note and the planned and actual dates apply to every selected planting, and
  the same note is stored in each event. The actual date defaults to the observation's
  date; planned and actual dates stay independent, and repeated event types are allowed.
- **Change cycle status** loads the planting's recorded dates, categories and evaluations
  and offers **Start**, **Complete**, **Reopen** and **Return to Planned**, with
  corrections between any two statuses.

**Add another action** appends a second block with its own action choice, planting picker
and fields, so a single save can record a replanting on one planting and a sowing on
another. Each block follows the observation date for its own default dates and loads its
own cycle details. A planting may appear in at most one block per save. A filled block can
be minimized to a short summary while you work on the others — it still saves with its
values — and removed again before saving; both work from the keyboard. Without JavaScript
the form keeps today's single block and notes that adding several actions needs JavaScript.

The plantings an action touches are linked automatically. One save commits the observation,
all actions, links, evaluations and photos together, and every action runs once even if the
save is retried. Editing or deleting the observation later never repeats the actions.
Without JavaScript, choose an existing planting and use **Load planting details** before
editing cycle fields.

Two limits are deliberate: a block cloned with **Add another action** keeps a native photo
picker without the preview enhancement, and a minimized block is expanded again after a
reload — minimizing declutters the current page and is not saved state.

## Recorded events

An observation keeps the planting events it recorded. They appear on the observation page
with the kind, date and note of each, and each links to its planting, where it is also in
the planting's history.

The edit form lists one row per recorded event. A recorded row keeps its planting and can
change its event type, dates and note, or be ticked for removal, which deletes that event
from the planting history in the same save. A blank row adds an event for another planting.
Every row is saved with the observation, so an event that was changed or removed elsewhere
in the meantime is refused and reported instead of being overwritten or deleted twice.

Deleting the observation keeps the events it recorded: they stay in the planting history
and only their link to the removed observation goes.

## Editing and deleting

Open an observation to read it. The author may edit or delete it; an active administrator
may edit or delete any entry; every other active account can read it. **Edit** appears only
on entries you may change.

- Editing changes the date, title, note, links, photos, recorded events and **Show in
  calendar**. A stale form is rejected instead of overwriting a newer change. Clearing the
  tick removes the observation's own calendar item; an event it created keeps its place.
- Deleting requires confirmation and permanently removes the title, note, links and photos,
  including private originals. Linked registers and plantings, and their photos, remain, and
  the events the observation recorded stay in the planting history.
- Photo captions and order are maintained as described in
  [Photos](getting-started.md#photos); editors also delete a photo from the observation
  page with confirmation. Images an observation borrows from linked records are maintained
  on the record that owns them, not from the observation page. A photo-only observation
  must keep one photo; add a note before removing the last one.
- Record details and histories show the latest linked observations with a count and a link
  to the filtered diary.

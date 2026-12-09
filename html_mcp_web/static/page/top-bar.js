// The top bar: one row at every width. The artifacts' tabs take the room the rest leaves and
// scroll sideways, and while the bar would still spill over it gives way a step at a time
// (shared/bar-fit.js): the file and its status go, Settings goes into the ⋯ menu, the bar's parts
// draw closer together, and last the view tabs' names end in an ellipsis. A phone's bar starts
// with the first three taken (style.css). attachTopBar() keeps it fitted.

import { keepBarFitted } from "../shared/bar-fit.js";
import { $ } from "../shared/dom.js";

const TOPBAR_STEPS = ["no-meta", "icons", "tight", "tabs-cut"];

export function attachTopBar() {
  keepBarFitted($(".topbar"), TOPBAR_STEPS);
}

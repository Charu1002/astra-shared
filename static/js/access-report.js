/**
 * Access Report — SVG Gantt chart, simultaneous count line chart, and table rendering.
 *
 * Reads embedded JSON from #report-data and renders:
 * 1. KPI highlight cards (formatted durations)
 * 2. SVG Gantt chart (per-satellite access bars with hover tooltips)
 * 3. Simultaneous satellite count line chart
 * 4. Access intervals table
 * 5. Gap intervals table
 * 6. Collapsible section toggle logic
 */

(function () {
    "use strict";

    var dataEl = document.getElementById("report-data");
    if (!dataEl) return;

    var timeline = JSON.parse(dataEl.dataset.timeline);
    var accesses = JSON.parse(dataEl.dataset.accesses);
    var gaps = JSON.parse(dataEl.dataset.gaps);
    var summary = JSON.parse(dataEl.dataset.summary);

    // --- Duration formatting ---

    function formatDuration(seconds) {
        if (seconds < 60) return seconds.toFixed(1) + "s";
        if (seconds < 3600) {
            var m = Math.floor(seconds / 60);
            var s = (seconds % 60).toFixed(0);
            return m + "m " + s + "s";
        }
        var h = Math.floor(seconds / 3600);
        var m2 = Math.floor((seconds % 3600) / 60);
        return h + "h " + m2 + "m";
    }

    function formatTimestamp(iso) {
        // Show HH:MM:SS from ISO string
        var d = new Date(iso);
        if (isNaN(d.getTime())) return iso;
        return d.toISOString().slice(11, 19) + "Z";
    }

    // Format summary durations nicely
    function updateDurations() {
        var dur = summary.total_duration_s;
        var el = document.getElementById("analysisDuration");
        // Say what the duration is measured over: the run's own window (gaps at
        // the start and end count) or only the span of visible rows.
        var windowLabel = summary.window_source === "run" ? " (run window)" : " (data span)";
        if (el) el.textContent = formatDuration(dur) + windowLabel;

        var fields = [
            ["accessMin", summary.access_duration_min_s],
            ["accessMean", summary.access_duration_mean_s],
            ["accessMax", summary.access_duration_max_s],
            ["gapMin", summary.gap_duration_min_s],
            ["gapMean", summary.gap_duration_mean_s],
            ["gapMax", summary.gap_duration_max_s],
            ["tagap", summary.time_avg_gap_s],
            ["meanResp", summary.mean_response_time_s],
            ["maxResp", summary.max_response_time_s],
            ["kpiMeanResp", summary.mean_response_time_s],
        ];
        fields.forEach(function (pair) {
            var cell = document.getElementById(pair[0]);
            if (cell && pair[1] !== undefined) cell.textContent = formatDuration(pair[1]);
        });
    }

    // --- Collapsible sections ---

    function initCollapsible() {
        var sections = document.querySelectorAll(".collapsible-section");
        sections.forEach(function (section) {
            var header = section.querySelector(".collapsible-header");
            if (!header) return;

            function toggle() {
                section.classList.toggle("collapsed");
            }

            header.addEventListener("click", toggle);
            header.addEventListener("keydown", function (e) {
                if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    toggle();
                }
            });
        });
    }

    // --- SVG helpers ---

    function svgEl(tag, attrs) {
        var el = document.createElementNS("http://www.w3.org/2000/svg", tag);
        if (attrs) {
            Object.keys(attrs).forEach(function (k) { el.setAttribute(k, attrs[k]); });
        }
        return el;
    }

    // --- Gantt Chart ---

    function renderGanttChart() {
        var container = document.getElementById("ganttChart");
        if (!container || !timeline.satellites || timeline.satellites.length === 0) {
            if (container) container.innerHTML = '<p style="color:#6b7f99;text-align:center;">No access data to display.</p>';
            return;
        }

        var sats = timeline.satellites;
        var bars = timeline.bars;

        // Enable vertical scroll when many satellites
        if (sats.length > 25) {
            container.classList.add("chart-container-scroll");
        } else {
            container.classList.remove("chart-container-scroll");
        }

        // Dimensions
        var labelWidth = 120;
        var chartPadTop = 30;
        var chartPadBottom = 30;
        var rowHeight = 22;
        var barHeight = 14;
        var chartWidth = Math.max(container.clientWidth - 32, 600);
        var plotWidth = chartWidth - labelWidth - 20;
        var chartHeight = chartPadTop + sats.length * rowHeight + chartPadBottom;

        var svg = svgEl("svg", { width: chartWidth, height: chartHeight });

        // Title
        var title = svgEl("text", {
            x: labelWidth + plotWidth / 2, y: 16,
            "text-anchor": "middle", "class": "chart-title"
        });
        title.textContent = "Satellite Visibility Gantt";
        svg.appendChild(title);

        // Y-axis labels (satellite IDs)
        sats.forEach(function (sat, i) {
            var y = chartPadTop + i * rowHeight + rowHeight / 2 + 4;
            var label = svgEl("text", {
                x: labelWidth - 8, y: y,
                "text-anchor": "end", "class": "chart-label"
            });
            label.textContent = sat.length > 16 ? sat.slice(0, 15) + "\u2026" : sat;
            svg.appendChild(label);

            // Row guideline
            var line = svgEl("line", {
                x1: labelWidth, y1: chartPadTop + i * rowHeight + rowHeight,
                x2: labelWidth + plotWidth, y2: chartPadTop + i * rowHeight + rowHeight,
                "class": "chart-axis-line"
            });
            svg.appendChild(line);
        });

        // Satellite index map
        var satIndex = {};
        sats.forEach(function (s, i) { satIndex[s] = i; });

        // Draw system-level gap highlights (full-height red bands)
        gaps.forEach(function (g) {
            var gs = new Date(g.start);
            var ge = new Date(g.end);
            var ts = new Date(timeline.start_iso);
            var dur = timeline.duration_s;
            var x1 = labelWidth + ((gs - ts) / 1000 / dur) * plotWidth;
            var x2 = labelWidth + ((ge - ts) / 1000 / dur) * plotWidth;
            var w = Math.max(x2 - x1, 2);
            var rect = svgEl("rect", {
                x: x1, y: chartPadTop,
                width: w, height: sats.length * rowHeight,
                "class": "gap-bar"
            });
            var tt = svgEl("title");
            tt.textContent = "System Gap: " + formatDuration(g.duration_s);
            rect.appendChild(tt);
            svg.appendChild(rect);
        });

        // Draw access bars
        bars.forEach(function (bar) {
            var idx = satIndex[bar.sat];
            if (idx === undefined) return;
            var x = labelWidth + bar.start_frac * plotWidth;
            var w = Math.max((bar.end_frac - bar.start_frac) * plotWidth, 2);
            var y = chartPadTop + idx * rowHeight + (rowHeight - barHeight) / 2;

            var rect = svgEl("rect", {
                x: x, y: y, width: w, height: barHeight,
                rx: 2, ry: 2, "class": "gantt-bar"
            });
            var tt = svgEl("title");
            tt.textContent = bar.sat + "\n" +
                formatTimestamp(bar.start_iso) + " \u2013 " + formatTimestamp(bar.end_iso) +
                "\nDuration: " + formatDuration(bar.duration_s);
            rect.appendChild(tt);
            svg.appendChild(rect);
        });

        // X-axis time labels
        var numTicks = Math.min(8, Math.max(3, Math.floor(plotWidth / 100)));
        for (var i = 0; i <= numTicks; i++) {
            var frac = i / numTicks;
            var x = labelWidth + frac * plotWidth;
            var timeSec = frac * timeline.duration_s;
            var timeDate = new Date(new Date(timeline.start_iso).getTime() + timeSec * 1000);

            var tick = svgEl("line", {
                x1: x, y1: chartPadTop + sats.length * rowHeight,
                x2: x, y2: chartPadTop + sats.length * rowHeight + 6,
                "class": "chart-axis-line"
            });
            svg.appendChild(tick);

            var label = svgEl("text", {
                x: x, y: chartPadTop + sats.length * rowHeight + 20,
                "text-anchor": "middle", "class": "chart-axis-text"
            });
            label.textContent = timeDate.toISOString().slice(11, 19);
            svg.appendChild(label);
        }

        container.innerHTML = "";
        container.appendChild(svg);
    }

    // --- Simultaneous Count Line Chart ---

    function renderCountChart() {
        var container = document.getElementById("countChart");
        if (!container || !timeline.sim_count || timeline.sim_count.length === 0) return;

        var data = timeline.sim_count;
        var maxCount = Math.max(timeline.max_simultaneous || 1, 1);

        var chartWidth = Math.max(container.clientWidth - 32, 600);
        var labelWidth = 120;
        var plotWidth = chartWidth - labelWidth - 20;
        var plotHeight = 80;
        var padTop = 24;
        var padBottom = 8;
        var chartHeight = padTop + plotHeight + padBottom;

        var svg = svgEl("svg", { width: chartWidth, height: chartHeight });

        // Title
        var title = svgEl("text", {
            x: labelWidth + plotWidth / 2, y: 16,
            "text-anchor": "middle", "class": "chart-title"
        });
        title.textContent = "Simultaneous Satellites";
        svg.appendChild(title);

        // Y-axis labels
        for (var v = 0; v <= maxCount; v++) {
            var y = padTop + plotHeight - (v / maxCount) * plotHeight;
            var label = svgEl("text", {
                x: labelWidth - 8, y: y + 4,
                "text-anchor": "end", "class": "chart-axis-text"
            });
            label.textContent = v;
            svg.appendChild(label);

            var line = svgEl("line", {
                x1: labelWidth, y1: y, x2: labelWidth + plotWidth, y2: y,
                "class": "chart-axis-line"
            });
            svg.appendChild(line);
        }

        // Draw gap bands (behind the count line)
        gaps.forEach(function (g) {
            var gs = new Date(g.start);
            var ge = new Date(g.end);
            var ts = new Date(timeline.start_iso);
            var dur = timeline.duration_s;
            var x1 = labelWidth + ((gs - ts) / 1000 / dur) * plotWidth;
            var x2 = labelWidth + ((ge - ts) / 1000 / dur) * plotWidth;
            var w = Math.max(x2 - x1, 2);
            var rect = svgEl("rect", {
                x: x1, y: padTop,
                width: w, height: plotHeight,
                "class": "gap-bar"
            });
            var tt = svgEl("title");
            tt.textContent = "System Gap: " + formatDuration(g.duration_s);
            rect.appendChild(tt);
            svg.appendChild(rect);
        });

        // Build area path (step function)
        var areaPoints = "M " + labelWidth + " " + (padTop + plotHeight);
        var linePoints = "M";

        data.forEach(function (pt, i) {
            var x = labelWidth + pt.time_frac * plotWidth;
            var y = padTop + plotHeight - (pt.count / maxCount) * plotHeight;

            if (i > 0) {
                // Step: horizontal then vertical
                areaPoints += " L " + x + " " + (padTop + plotHeight - (data[i - 1].count / maxCount) * plotHeight);
                linePoints += " L " + x + " " + (padTop + plotHeight - (data[i - 1].count / maxCount) * plotHeight);
            }

            areaPoints += " L " + x + " " + y;
            linePoints += (i === 0 ? " " : " L ") + x + " " + y;
        });

        // Close area
        var lastX = labelWidth + data[data.length - 1].time_frac * plotWidth;
        areaPoints += " L " + lastX + " " + (padTop + plotHeight) + " Z";

        var area = svgEl("path", { d: areaPoints, "class": "count-area" });
        svg.appendChild(area);

        var line = svgEl("path", { d: linePoints, "class": "count-line" });
        svg.appendChild(line);

        container.innerHTML = "";
        container.appendChild(svg);
    }

    // --- Data Tables ---

    function renderAccessTable() {
        var tbody = document.querySelector("#accessTable tbody");
        if (!tbody || !accesses) return;

        var html = "";
        accesses.forEach(function (a, i) {
            html += "<tr>" +
                "<td>" + (i + 1) + "</td>" +
                "<td>" + escapeHtml(a.satellite) + "</td>" +
                "<td>" + formatTimestamp(a.start) + "</td>" +
                "<td>" + formatTimestamp(a.end) + "</td>" +
                "<td>" + formatDuration(a.duration_s) + "</td>" +
                "</tr>";
        });
        tbody.innerHTML = html;
    }

    function renderGapTable() {
        var tbody = document.querySelector("#gapTable tbody");
        if (!tbody || !gaps) return;

        var html = "";
        gaps.forEach(function (g, i) {
            html += "<tr>" +
                "<td>" + (i + 1) + "</td>" +
                "<td>" + formatTimestamp(g.start) + "</td>" +
                "<td>" + formatTimestamp(g.end) + "</td>" +
                "<td>" + formatDuration(g.duration_s) + "</td>" +
                "</tr>";
        });
        tbody.innerHTML = html;
    }

    function escapeHtml(s) {
        var div = document.createElement("div");
        div.textContent = s;
        return div.innerHTML;
    }

    // --- Init ---

    updateDurations();
    initCollapsible();
    renderGanttChart();
    renderCountChart();
    renderAccessTable();
    renderGapTable();

    // Resize handler for charts
    var resizeTimeout;
    window.addEventListener("resize", function () {
        clearTimeout(resizeTimeout);
        resizeTimeout = setTimeout(function () {
            renderGanttChart();
            renderCountChart();
        }, 200);
    });
})();

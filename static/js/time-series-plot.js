/**
 * Time Series Plot - PFD time-series and mask-overlay rendering.
 */

(function () {
    "use strict";

    var dataEl = document.getElementById("time-series-data");
    if (!dataEl) return;

    var receivedPowerSeries = JSON.parse(dataEl.dataset.receivedPowerSeries || '{"available":false}');
    var cnSeries = JSON.parse(dataEl.dataset.cnSeries || '{"available":false}');
    var pfdAnalysis = JSON.parse(dataEl.dataset.pfdAnalysis || '{"available":false}');

    function svgEl(tag, attrs) {
        var el = document.createElementNS("http://www.w3.org/2000/svg", tag);
        if (attrs) {
            Object.keys(attrs).forEach(function (k) { el.setAttribute(k, attrs[k]); });
        }
        return el;
    }

    function finiteNumbers(values) {
        return values.filter(function (v) {
            return typeof v === "number" && isFinite(v);
        });
    }

    function rangeWithPadding(values, fallbackMin, fallbackMax) {
        var nums = finiteNumbers(values);
        if (nums.length === 0) return { min: fallbackMin, max: fallbackMax };
        var min = Math.min.apply(null, nums);
        var max = Math.max.apply(null, nums);
        if (min === max) {
            min -= 1;
            max += 1;
        }
        var pad = Math.max((max - min) * 0.08, 0.5);
        return { min: min - pad, max: max + pad };
    }

    function formatTimeTickLabel(iso, includeDate) {
        if (!iso) return "";
        var d = new Date(iso);
        if (!isNaN(d.getTime())) {
            var time = d.toISOString().slice(11, 19);
            return includeDate ? d.toISOString().slice(0, 10) + " " + time : time;
        }
        var text = String(iso);
        var match = text.match(/T(\d{2}:\d{2}:\d{2})/);
        if (match) return includeDate ? text.slice(0, 10) + " " + match[1] : match[1];
        return text.length > 19 ? text.slice(0, 19) : text;
    }

    function buildTimeTicks(series, maxTicks) {
        var points = (series || []).filter(function (pt) {
            return typeof pt.time_frac === "number" && isFinite(pt.time_frac) && pt.time_iso;
        }).sort(function (a, b) {
            return a.time_frac - b.time_frac;
        });
        if (points.length === 0) return [];

        var unique = [];
        points.forEach(function (pt) {
            if (unique.length === 0 || unique[unique.length - 1].time_iso !== pt.time_iso) {
                unique.push(pt);
            }
        });

        var tickCount = Math.min(Math.max(maxTicks || 5, 2), unique.length);
        if (unique.length <= tickCount) return unique;

        var ticks = [];
        for (var i = 0; i < tickCount; i++) {
            var idx = Math.round(i * (unique.length - 1) / (tickCount - 1));
            if (ticks.length === 0 || ticks[ticks.length - 1].time_iso !== unique[idx].time_iso) {
                ticks.push(unique[idx]);
            }
        }
        return ticks;
    }

    function drawAxes(svg, dims, yRange, xLabel, yLabel, xTicks) {
        var left = dims.left;
        var top = dims.top;
        var width = dims.width;
        var height = dims.height;

        svg.appendChild(svgEl("line", {
            x1: left, y1: top + height, x2: left + width, y2: top + height,
            "class": "chart-axis-line"
        }));
        svg.appendChild(svgEl("line", {
            x1: left, y1: top, x2: left, y2: top + height,
            "class": "chart-axis-line"
        }));

        for (var i = 0; i <= 4; i++) {
            var frac = i / 4;
            var y = top + height - frac * height;
            var val = yRange.min + frac * (yRange.max - yRange.min);
            svg.appendChild(svgEl("line", {
                x1: left, y1: y, x2: left + width, y2: y,
                "class": "chart-axis-line"
            }));
            var label = svgEl("text", {
                x: left - 8, y: y + 4,
                "text-anchor": "end", "class": "chart-axis-text"
            });
            label.textContent = val.toFixed(1);
            svg.appendChild(label);
        }

        var ticks = xTicks || [];
        if (ticks.length > 0) {
            var firstDate = String(ticks[0].time_iso || "").slice(0, 10);
            var includeDate = ticks.some(function (tick) {
                return String(tick.time_iso || "").slice(0, 10) !== firstDate;
            });
            ticks.forEach(function (tick) {
                var x = left + Math.max(0, Math.min(1, tick.time_frac)) * width;
                svg.appendChild(svgEl("line", {
                    x1: x, y1: top + height, x2: x, y2: top + height + 6,
                    "class": "chart-axis-line"
                }));
                var tickLabel = svgEl("text", {
                    x: x, y: top + height + 20,
                    "text-anchor": "middle", "class": "chart-axis-text"
                });
                tickLabel.textContent = formatTimeTickLabel(tick.time_iso, includeDate);
                svg.appendChild(tickLabel);
            });
        }

        var xText = svgEl("text", {
            x: left + width / 2, y: top + height + 46,
            "text-anchor": "middle", "class": "chart-axis-text"
        });
        xText.textContent = xLabel;
        svg.appendChild(xText);

        var yText = svgEl("text", {
            x: 16, y: top + height / 2,
            "text-anchor": "middle", "class": "chart-axis-text",
            transform: "rotate(-90 16 " + (top + height / 2) + ")"
        });
        yText.textContent = yLabel;
        svg.appendChild(yText);
    }

    function pathFromPoints(points) {
        return points.map(function (pt, i) {
            return (i === 0 ? "M " : " L ") + pt.x + " " + pt.y;
        }).join("");
    }

    function addLineLegendItem(svg, x, y, className, label, dashed) {
        svg.appendChild(svgEl("line", {
            x1: x, y1: y - 4, x2: x + 24, y2: y - 4,
            "class": className,
            "stroke-dasharray": dashed ? "6 4" : ""
        }));
        var text = svgEl("text", {
            x: x + 32, y: y,
            "class": "chart-axis-text"
        });
        text.textContent = label;
        svg.appendChild(text);
    }

    function addPointLegendItem(svg, x, y, className, label) {
        svg.appendChild(svgEl("circle", {
            cx: x + 12, cy: y - 4, r: 3,
            "class": className
        }));
        var text = svgEl("text", {
            x: x + 32, y: y,
            "class": "chart-axis-text"
        });
        text.textContent = label;
        svg.appendChild(text);
    }

    function addPfdTimeSeriesLegend(svg, x, y, includeReference, includeLimit) {
        addLineLegendItem(svg, x, y, "pfd-line", "PFD", false);
        if (includeReference) {
            addLineLegendItem(svg, x + 96, y, "pfd-ref-line", "Spectral PFD", false);
        }
        if (includeLimit) {
            addLineLegendItem(svg, x + 272, y, "pfd-limit-line", "Limit", true);
        } else {
            addLegendText(svg, x + 272, y, "No limit selected");
        }
    }

    function addPfdMaskLegend(svg, x, y, includeLimit) {
        addPointLegendItem(svg, x, y, "pfd-point", "Spectral PFD");
        if (includeLimit) {
            addLineLegendItem(svg, x + 176, y, "pfd-limit-line", "Limit", true);
        } else {
            addLegendText(svg, x + 176, y, "No limit selected");
        }
    }

    function addLegendText(svg, x, y, label) {
        var text = svgEl("text", {
            x: x, y: y,
            "class": "chart-axis-text"
        });
        text.textContent = label;
        svg.appendChild(text);
    }

    function addPfdTimeSeriesNote(svg, x, y) {
        var note = svgEl("text", {
            x: x, y: y,
            "class": "chart-axis-text"
        });
        note.textContent = "PFD: free-space PFD in dBW/m^2; Spectral PFD: PFD normalized to the selected reference bandwidth; Limit: ITU mask limit at arrival angle.";
        svg.appendChild(note);
    }

    function addPfdMaskNote(svg, x, y) {
        var note = svgEl("text", {
            x: x, y: y,
            "class": "chart-axis-text"
        });
        note.textContent = "Spectral PFD: PFD normalized to the selected reference bandwidth; Limit: ITU mask limit at arrival angle.";
        svg.appendChild(note);
    }

    function renderMetricTimeSeriesChart(containerId, seriesData, lineClass, fallbackMin, fallbackMax) {
        var container = document.getElementById(containerId);
        if (!container || !seriesData.available) return;

        var series = (seriesData.points || []).filter(function (pt) {
            return typeof pt.value === "number" && isFinite(pt.value);
        });
        if (series.length === 0) {
            container.innerHTML = '<p style="color:#6b7f99;text-align:center;">' +
                (seriesData.message || "Data is not available.") + '</p>';
            return;
        }

        var chartWidth = Math.max(container.clientWidth - 32, 700);
        var dims = { left: 78, top: 34, width: chartWidth - 108, height: 180 };
        var chartHeight = dims.top + dims.height + 90;
        var svg = svgEl("svg", { width: chartWidth, height: chartHeight });

        var title = svgEl("text", {
            x: dims.left + dims.width / 2, y: 18,
            "text-anchor": "middle", "class": "chart-title"
        });
        title.textContent = seriesData.title || "Time Series";
        svg.appendChild(title);

        var yRange = rangeWithPadding(series.map(function (pt) { return pt.value; }), fallbackMin, fallbackMax);
        var yScale = function (v) {
            return dims.top + dims.height - ((v - yRange.min) / (yRange.max - yRange.min)) * dims.height;
        };
        var xScale = function (frac) {
            return dims.left + Math.max(0, Math.min(1, frac)) * dims.width;
        };

        drawAxes(svg, dims, yRange, "Time", seriesData.y_label || "", buildTimeTicks(series, 8));

        var linePoints = series.map(function (pt) {
            return { x: xScale(pt.time_frac), y: yScale(pt.value) };
        });
        svg.appendChild(svgEl("path", { d: pathFromPoints(linePoints), "class": lineClass }));

        series.forEach(function (pt) {
            var circle = svgEl("circle", {
                cx: xScale(pt.time_frac),
                cy: yScale(pt.value),
                r: 2.4,
                "class": lineClass + "-point"
            });
            var tt = svgEl("title");
            tt.textContent = (pt.sat || "Satellite") + "\n" +
                "Value: " + pt.value.toFixed(3) + " " + (seriesData.y_label || "") +
                (pt.time_iso ? "\nTime: " + pt.time_iso : "");
            circle.appendChild(tt);
            svg.appendChild(circle);
        });

        container.innerHTML = "";
        container.appendChild(svg);
    }

    function renderPfdTimeSeriesChart() {
        var container = document.getElementById("pfdTimeSeriesChart");
        if (!container || !pfdAnalysis.available) return;

        var series = (pfdAnalysis.time_series || []).filter(function (pt) {
            return typeof pt.pfd === "number" && isFinite(pt.pfd);
        });
        if (series.length === 0) {
            container.innerHTML = '<p style="color:#6b7f99;text-align:center;">PFD data is not available.</p>';
            return;
        }

        var chartWidth = Math.max(container.clientWidth - 32, 700);
        var dims = { left: 78, top: 34, width: chartWidth - 108, height: 180 };
        var chartHeight = dims.top + dims.height + 130;
        var svg = svgEl("svg", { width: chartWidth, height: chartHeight });

        var title = svgEl("text", {
            x: dims.left + dims.width / 2, y: 18,
            "text-anchor": "middle", "class": "chart-title"
        });
        title.textContent = "PFD Time Series";
        svg.appendChild(title);

        var yVals = [];
        series.forEach(function (pt) {
            yVals.push(pt.pfd);
            if (typeof pt.pfd_ref === "number") yVals.push(pt.pfd_ref);
            if (typeof pt.limit === "number") yVals.push(pt.limit);
        });
        var yRange = rangeWithPadding(yVals, -160, -80);
        var yScale = function (v) {
            return dims.top + dims.height - ((v - yRange.min) / (yRange.max - yRange.min)) * dims.height;
        };
        var xScale = function (frac) {
            return dims.left + Math.max(0, Math.min(1, frac)) * dims.width;
        };

        drawAxes(svg, dims, yRange, "Time", "dBW/m\u00B2", buildTimeTicks(series, 8));

        var pfdPoints = series.map(function (pt) {
            return { x: xScale(pt.time_frac), y: yScale(pt.pfd) };
        });
        svg.appendChild(svgEl("path", { d: pathFromPoints(pfdPoints), "class": "pfd-line" }));

        var pfdRefSeries = series.filter(function (pt) {
            return typeof pt.pfd_ref === "number" && isFinite(pt.pfd_ref);
        });
        if (pfdRefSeries.length > 0) {
            var pfdRefPoints = pfdRefSeries.map(function (pt) {
                return { x: xScale(pt.time_frac), y: yScale(pt.pfd_ref) };
            });
            svg.appendChild(svgEl("path", { d: pathFromPoints(pfdRefPoints), "class": "pfd-ref-line" }));
        }

        var limitSeries = series.filter(function (pt) {
            return typeof pt.limit === "number" && isFinite(pt.limit);
        });
        if (limitSeries.length > 0) {
            var limitPoints = limitSeries.map(function (pt) {
                return { x: xScale(pt.time_frac), y: yScale(pt.limit) };
            });
            svg.appendChild(svgEl("path", { d: pathFromPoints(limitPoints), "class": "pfd-limit-line" }));
        }

        addPfdTimeSeriesLegend(svg, dims.left + 8, chartHeight - 48, pfdRefSeries.length > 0, limitSeries.length > 0);
        addPfdTimeSeriesNote(svg, dims.left + 8, chartHeight - 18);

        container.innerHTML = "";
        container.appendChild(svg);
    }

    function renderPfdMaskChart() {
        var container = document.getElementById("pfdMaskChart");
        if (!container || !pfdAnalysis.available) return;

        var points = (pfdAnalysis.mask_points || []).filter(function (pt) {
            return typeof pt.elevation === "number" && typeof pt.pfd_ref === "number";
        });
        if (points.length === 0) {
            container.innerHTML = '<p style="color:#6b7f99;text-align:center;">PFD mask data is not available.</p>';
            return;
        }

        var chartWidth = Math.max(container.clientWidth - 32, 700);
        var dims = { left: 78, top: 34, width: chartWidth - 108, height: 190 };
        var chartHeight = dims.top + dims.height + 115;
        var svg = svgEl("svg", { width: chartWidth, height: chartHeight });

        var title = svgEl("text", {
            x: dims.left + dims.width / 2, y: 18,
            "text-anchor": "middle", "class": "chart-title"
        });
        title.textContent = "PFD Mask Overlay";
        svg.appendChild(title);

        var yVals = points.map(function (pt) { return pt.pfd_ref; });
        (pfdAnalysis.limit_line || []).forEach(function (pt) { yVals.push(pt.limit); });
        var yRange = rangeWithPadding(yVals, -160, -80);
        var xScale = function (deg) {
            return dims.left + (Math.max(0, Math.min(90, deg)) / 90) * dims.width;
        };
        var yScale = function (v) {
            return dims.top + dims.height - ((v - yRange.min) / (yRange.max - yRange.min)) * dims.height;
        };

        drawAxes(svg, dims, yRange, "Elevation Angle (deg)", "Spectral PFD (dBW/m\u00B2)");

        for (var tick = 0; tick <= 90; tick += 15) {
            var x = xScale(tick);
            var label = svgEl("text", {
                x: x, y: dims.top + dims.height + 18,
                "text-anchor": "middle", "class": "chart-axis-text"
            });
            label.textContent = tick;
            svg.appendChild(label);
        }

        var limitLine = pfdAnalysis.limit_line || [];
        if (limitLine.length > 0) {
            var linePts = limitLine.map(function (pt) {
                return { x: xScale(pt.elevation), y: yScale(pt.limit) };
            });
            svg.appendChild(svgEl("path", { d: pathFromPoints(linePts), "class": "pfd-limit-line" }));
        }

        points.forEach(function (pt) {
            var circle = svgEl("circle", {
                cx: xScale(pt.elevation),
                cy: yScale(pt.pfd_ref),
                r: 3,
                "class": "pfd-point"
            });
            var tt = svgEl("title");
            tt.textContent = (pt.sat || "Satellite") + "\n" +
                "Elevation: " + pt.elevation.toFixed(1) + "\u00B0\n" +
                "Spectral PFD: " + pt.pfd_ref.toFixed(3) + " dBW/m\u00B2" +
                (typeof pt.margin === "number" ? "\nMargin: " + pt.margin.toFixed(3) + " dB" : "");
            circle.appendChild(tt);
            svg.appendChild(circle);
        });

        addPfdMaskLegend(svg, dims.left + 8, chartHeight - 48, limitLine.length > 0);
        addPfdMaskNote(svg, dims.left + 8, chartHeight - 18);

        container.innerHTML = "";
        container.appendChild(svg);
    }

    renderMetricTimeSeriesChart("receivedPowerChart", receivedPowerSeries, "rx-power-line", -140, -40);
    renderMetricTimeSeriesChart("cnChart", cnSeries, "cn-line", -20, 30);
    renderPfdTimeSeriesChart();
    renderPfdMaskChart();

    var resizeTimeout;
    window.addEventListener("resize", function () {
        clearTimeout(resizeTimeout);
        resizeTimeout = setTimeout(function () {
            renderMetricTimeSeriesChart("receivedPowerChart", receivedPowerSeries, "rx-power-line", -140, -40);
            renderMetricTimeSeriesChart("cnChart", cnSeries, "cn-line", -20, 30);
            renderPfdTimeSeriesChart();
            renderPfdMaskChart();
        }, 200);
    });
})();

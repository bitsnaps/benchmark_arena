<script setup>
// Side-by-side comparison of the checked models (up to 5) + CTA to the
// full comparison page (specs, pricing, modalities) at #/compare.
// stats-55: benchmark columns follow the Avg-set selection 1:1 — the same
// columns as the leaderboard above (a deselected benchmark is one click
// away on the full comparison page, which still shows every leaderboard).
// Every column is sortable; the sorters sink missing cells to the bottom
// in BOTH directions (Buefy's default would float them to the top on desc).
import { computed } from 'vue';
import { useRouter } from 'vue-router';
import { SHORT } from '../lib/constants.js';
import { sinkLast } from '../lib/compareSort.js';
import { fmtScore, scoreColor, providerColor, initials } from '../lib/format.js';
import { GRADE_UNRATED, gradeTitle, valueGradeTitle, SPEED_TIER_TITLE } from '../lib/tiers.js';
import { useData } from '../stores/data.js';
import { useLeaderboard } from '../stores/leaderboard.js';

const router = useRouter();
const { benchmarks, coreBenchmarks, scoreForModel, tiersMode, gradeFor, gradeValueFor, gradeSpeedFor, gradeBoundsOverall, gradeBoundsValue, modelSlug, archivedScoreFor, archivedScoreTip, archiveLinkFor } = useData();
const { compareRows, clearCompare, isBest } = useLeaderboard();

// Score sorts by the live CL-weighted Score (follows the Avg set exactly
// like the leaderboard column); benchmark columns sort by the raw cell.
const byScore = sinkLast((r) => scoreForModel(r));
const byBench = (b) => sinkLast((r) => r[b] ?? null);

// stats-60: the same grade chips as the leaderboard rows (one shared mode,
// lib/tiers.js) — the compare panel must agree with what the table shows.
const showGrades = computed(() => tiersMode.value !== 'off');
const isAxisMode = computed(() => tiersMode.value === 'axis');
const gradeChipClass = (letter) =>
  `grade-chip grade-${letter === GRADE_UNRATED ? 'unrated' : letter.toLowerCase()}`;
const speedChipClass = (t) => `grade-chip grade-speed-${t}`;
const overallTip = (row) => gradeTitle(gradeFor(row) ?? GRADE_UNRATED, gradeBoundsOverall.value);
const valueTip = (row) => valueGradeTitle(gradeValueFor(row), gradeBoundsValue.value);
</script>

<template>
  <div v-if="compareRows.length" class="panel-lab mt cmp-panel" style="padding:1.1rem">
    <div class="row" style="justify-content:space-between;margin-bottom:.6rem">
      <h3 class="section-title" style="margin:0;font-size:1.15rem">
        Side by side · {{ compareRows.length }}/5
      </h3>
      <div class="row" style="gap:.5rem">
        <b-button size="is-small" type="is-primary" icon-left="table-columns" @click="router.push({ name: 'compare' })">
          Full comparison
        </b-button>
        <b-button size="is-small" icon-left="xmark" @click="clearCompare">Clear</b-button>
      </div>
    </div>
    <b-table :data="compareRows" narrowed hoverable scrollable :mobile-cards="false">
      <b-table-column field="name" label="Model" width="220" sticky sortable v-slot="props">
        <div class="model-cell">
          <span class="av" :style="{ background: providerColor(props.row.name).color }">
            {{ initials(props.row.name) }}
          </span>
          <div>
            <router-link
              class="model-link has-text-weight-semibold"
              :to="{ name: 'model', params: { slug: modelSlug(props.row.name) } }"
            >{{ props.row.name }}</router-link>
            <!-- stats-60: grade chips mirror the leaderboard (one shared mode) -->
            <div v-if="showGrades" class="cell-sub">
              <template v-if="!isAxisMode">
                <b-tooltip :label="overallTip(props.row)" type="is-dark" multilined :delay="100" append-to-body><span :class="gradeChipClass(gradeFor(props.row) ?? 'Unrated')">{{ gradeFor(props.row) ?? 'Unrated' }}</span></b-tooltip>
              </template>
              <template v-else>
                <b-tooltip :label="overallTip(props.row)" type="is-dark" multilined :delay="100" append-to-body><span :class="gradeChipClass(gradeFor(props.row) ?? 'Unrated')"><span class="grade-axis">Q</span>{{ gradeFor(props.row) ?? 'U' }}</span></b-tooltip>
                <b-tooltip v-if="gradeValueFor(props.row)" :label="valueTip(props.row)" type="is-dark" multilined :delay="100" append-to-body><span :class="gradeChipClass(gradeValueFor(props.row))"><span class="grade-axis">V</span>{{ gradeValueFor(props.row) }}</span></b-tooltip>
                <b-tooltip v-if="gradeSpeedFor(props.row)" :label="SPEED_TIER_TITLE" type="is-dark" multilined :delay="100" append-to-body><span :class="speedChipClass(gradeSpeedFor(props.row))"><span class="grade-axis">S</span>{{ gradeSpeedFor(props.row) }}</span></b-tooltip>
              </template>
            </div>
          </div>
        </div>
      </b-table-column>
      <b-table-column field="avg" label="Score" width="90" centered numeric sortable :custom-sort="byScore" v-slot="props">
        <span class="num" :style="{ color: scoreColor(scoreForModel(props.row)), fontWeight: 600 }">
          {{ fmtScore(scoreForModel(props.row)) }}
        </span>
      </b-table-column>
      <b-table-column
        v-for="b in coreBenchmarks"
        :key="b"
        :field="b"
        :label="SHORT[b] || b"
        width="85"
        centered
        numeric
        sortable
        header-class="core-col"
        :custom-sort="byBench(b)"
        v-slot="props"
      >
        <span v-if="props.row[b] !== null && props.row[b] !== undefined" :class="isBest(b, props.row) ? 'winner' : ''" :style="{ fontWeight: isBest(b, props.row) ? 700 : 500 }">
          {{ fmtScore(props.row[b]) }}
        </span>
        <!-- stats-105: a source-removed cell with a shipped-history value
             renders the last-known score DIMMED with the last-seen stamp
             (plus the verified stats-49 link when one exists) — the same
             lane the leaderboard table above renders (stats-104). Values
             live only in models_meta, never in row cells, so Score, CL,
             the winner highlight and both sort directions ignore them by
             construction (sinkLast sees the null fresh cell). -->
        <span v-else-if="archivedScoreFor(props.row, b)" class="arch-score" :title="archivedScoreTip(props.row, b)" :aria-label="archivedScoreTip(props.row, b)" @click.stop><span class="num" style="opacity:.5">{{ fmtScore(archivedScoreFor(props.row, b).value) }}</span><a v-if="archiveLinkFor(props.row, b)" class="arch-link" :href="archiveLinkFor(props.row, b)" target="_blank" rel="noopener noreferrer" aria-label="Verified archived page on the source" style="margin-left:.25rem" @click.stop><i class="fas fa-arrow-up-right-from-square" style="font-size:.62rem"></i></a></span>
        <span v-else>{{ fmtScore(props.row[b]) }}</span>
      </b-table-column>
    </b-table>
    <p class="cell-sub mt-sm">
      Teal = best in the row across the selected models.
      Columns follow the Avg set — {{ coreBenchmarks.length }} of {{ benchmarks.length }} leaderboards shown; hidden ones stay on the full comparison page.
      <!-- stats-105: archived lane discloses itself here too -->
      Dimmed = last-known score the source no longer lists — reference only, excluded from every average.
    </p>
  </div>
</template>

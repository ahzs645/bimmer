# RVT/IFC -> Minecraft voxel pipeline.
# Override the source file or resolution on the command line, e.g.:
#   make p1 IFC="Some Other Model.ifc"
#   make rvt RVT="Some Other Model.rvt"
#   make voxels PITCH=0.25 NAME=unbc_25cm

IFC   ?= UNBC Model - 2026-06-30 - FINAL (Fixed Library).ifc
RVT   ?= UNBC Model - 2026-06-30 - FINAL (Fixed Library) (1).rvt
PITCH ?= 1.0
NAME  ?= unbc_$(subst .,p,$(PITCH))m
PY    := .venv/bin/python
# Which pipeline output the renderer dev servers load (run 'make p1' first).
WORLD ?= out/unbc_1m
MCWEB_WORLD ?= $(WORLD)

.PHONY: campus campus-check campus-second campus-part-main campus-part-14 campus-part-11 campus-materials campus-world campus-rustcraft play-minecraft play-rustcraft campus-lidar campus-page campus-update campus-keep campus-load help setup parser-setup parser-check contract rectify-preview \
        fixture fixture-recovery walk inspect confirm selftest rectify-plan p1 p05 all voxels rvt \
        viewer mcweb blockcraft blockcraft-static blockcraft-stop clean

help:
	@echo "Pipeline:"
	@echo "  make setup             create .venv and install dependencies"
	@echo "  make p1                full pipeline at 1.0 m  -> out/unbc_1m + viewer data"
	@echo "  make p05               full pipeline at 0.5 m  -> out/unbc_0p5m + viewer data"
	@echo "  make all               run both p1 and p05"
	@echo "  make voxels            full pipeline at PITCH=$(PITCH) (NAME=$(NAME))"
	@echo ""
	@echo "Parser (RVT -> IFC without Revit, via the parsers/reviter submodule):"
	@echo "  make parser-setup      check out the submodule and install its deps"
	@echo "  make parser-check      preflight the parser (needs no model)"
	@echo "  make rvt               RVT=$(RVT) straight through to a world"
	@echo "  make contract          grade IFC=... against what the engine reads"
	@echo "  make rectify-preview   see what --rectify would do to IFC=..., in seconds"
	@echo "  make rectify-plan      the same wings drawn as an architectural plan, by the parser"
	@echo ""
	@echo "Campus from the PGMaps floor plans (no IFC or RVT; see CAMPUS.md):"
	@echo "  make campus            PGMAPS=$(PGMAPS) -> $(CAMPUS), then walk every stair"
	@echo "  make campus-lidar      read the ground, trees and undrawn buildings from the survey again"
	@echo "  make campus-page       the web page: map, downloads and the world to walk in"
	@echo "  make campus-check      walk and audit the build that is already there"
	@echo "  make campus-second     walk it all again on another copy of Minecraft's movement (needs cargo)"
	@echo "  make campus-materials  campus/materials.json changed: the rooms in new materials, no build"
	@echo "  make campus-world      Minecraft world save (.zip) of the build"
	@echo "  make play-minecraft   walk around in the browser"
	@echo "  make play-rustcraft   the same campus in Rustcraft: puts the world there, gets the game, starts it"
	@echo "  make campus-rustcraft  the same campus as a world of Rustcraft (desktop game)"
	@echo "  make campus-keep       SAVE=world.zip -> keep what was built in the game"
	@echo "  make campus-update     newest PGMaps, and everything kept put back on it"
	@echo "  make campus-load       [PIECES=\"07 04/2\"] schematics from the stored pieces, no build"
	@echo ""
	@echo "Checking a build by walking it (no model, no client, no network):"
	@echo "  make fixture           build a small IFC test building with an off-grid wing"
	@echo "  make fixture-recovery  the same building shaped as an RVT recovery, both walked"
	@echo "  make walk              first-person walkthrough of WORLD=$(WORLD)"
	@echo "  make inspect           sweep the interior: cut-off pockets, leaks, stairs"
	@echo "  make confirm           first-person frames for what inspect claims"
	@echo "  make selftest          every engine self-test, no model needed"
	@echo ""
	@echo "Renderer dev servers (all load WORLD=$(WORLD); override with WORLD=out/unbc_0p5m):"
	@echo "  make viewer            Three.js inspection viewer      http://127.0.0.1:8765/"
	@echo "  make mcweb             minecraft-web-client (real vanilla blocks: doors,"
	@echo "                         stairs, fences)                 http://localhost:3000/"
	@echo "  make blockcraft        BlockCraft, multiplayer dev (server :3002 + client)"
	@echo "                                                         http://localhost:3001/"
	@echo "  make blockcraft-static BlockCraft, serverless static build (what GitHub"
	@echo "                         Pages serves)                   http://localhost:3003/"
	@echo "  make blockcraft-stop   stop the BlockCraft dev server + client"
	@echo ""
	@echo "  make clean             remove generated out/ and web/data/ trees"

setup:
	/opt/homebrew/bin/python3.11 -m venv .venv
	$(PY) -m pip install --upgrade pip
	$(PY) -m pip install -r requirements-pipeline.txt pillow

# The parser is a Node/TypeScript project pinned as a submodule; the seam
# between it and this engine is the IFC contract, not code (see REVITER.md).
parser-setup:
	git submodule update --init parsers/reviter
	npm ci --prefix parsers/reviter

# Deliberately the system python, not $(PY): the preflight needs nothing but
# node, so it must be answerable before `make setup` has built the venv --
# which is exactly when someone is trying to find out why the parser will not
# run. `contract` and `rvt` do need the venv (ifcopenshell).
parser-check:
	python3 scripts/rvt_to_ifc.py --check

contract:
	$(PY) scripts/check_ifc_contract.py "$(IFC)"

# What --rectify would do, from wall placements alone: seconds, not the ~40
# minutes a full conversion takes to answer the same question.
rectify-preview:
	$(PY) scripts/preview_rectify.py "$(IFC)" \
	  --svg out/rectify-preview.svg --json out/rectify-preview.json

# A complete little building -- slabs, walls, openings, doors, an off-grid wing
# -- that the whole pipeline runs on in seconds. The UNBC model is in neither
# repository; this is what can be regression-tested without it.
fixture:
	$(PY) scripts/make_fixture_building.py --out out/fixture/building.ifc \
	  --storeys 2 --shared-placement
	$(PY) scripts/pipeline.py out/fixture/building.ifc --pitch 1.0 \
	  --name fixture --no-web --no-preview

# The same building written the way an RVT recovery writes it -- one shared
# placement, tessellated bodies -- through the same pipeline. If these two
# disagree, the RVT path is broken and no percentage on the Revit-exported
# file would have said so.
fixture-recovery: fixture
	$(PY) scripts/ifc_to_voxels.py out/fixture/building-recovery.ifc --pitch 1.0 \
	  --rectify --out-dir out/fixture-recovery
	@echo "--- Revit-shaped ---"      && $(PY) scripts/audit_walkability.py out/fixture/blocks.csv | head -1
	@echo "--- recovery-shaped ---"   && $(PY) scripts/audit_walkability.py out/fixture-recovery/blocks.csv | head -1

# Walk the world and render what a player sees. A percentage cannot show a
# corridor that pinches shut; this can.
walk:
	$(PY) scripts/walk_voxels.py "$(WORLD)/blocks.csv" --out "$(WORLD)/walk"
	$(PY) scripts/audit_walkability.py "$(WORLD)/blocks.csv"

# Where the cut-off cells are, where the envelope leaks, whether the stairs
# bend -- and a view from every region rather than one route.
inspect:
	$(PY) scripts/inspect_interior.py "$(WORLD)/blocks.csv" --out "$(WORLD)/inspect" --views 12

# The same sweep, but rendering the CLAIMS: climb the stairwells that turn,
# stand on the roof the player can reach, look up out of the holes, and look
# out through the openings they escape by. Numbers have been wrong here in
# ways only a frame showed.
confirm:
	$(PY) scripts/inspect_interior.py "$(WORLD)/blocks.csv" --out "$(WORLD)/confirm" \
	  --views 4 --stair-views 6 --outside-views 4

# Everything that can be checked without a model. Run before any push.
selftest:
	$(PY) scripts/ifc_to_voxels.py --self-test
	$(PY) scripts/inspect_interior.py --self-test
	$(PY) scripts/walk_voxels.py --self-test
	$(PY) scripts/preview_rectify.py --self-test
	$(PY) scripts/check_ifc_contract.py --self-test
	$(PY) scripts/rvt_to_ifc.py --self-test
	$(PY) scripts/campus/selftest.py

# PGMaps floor plans -> straightened -> snapped to blocks -> every stair walked
# with real Minecraft physics. CAMPUS.md explains the stages.
PGMAPS ?= campus/source
CAMPUS ?= out/campus
SCALE  ?= 1.0
# Where this world's layout, edits and pieces are kept. Another scale is another world.
KEEP   ?= $(if $(filter 1 1.0,$(SCALE)),campus/main,$(CAMPUS)/keep)
# The three buildings side by side, then one world of all of them on the LiDAR ground.
# A second opinion: other code, the newest version of the game, and every door opened by hand.
campus-second:
	cargo build --release --locked --quiet --manifest-path walker/second/Cargo.toml
	walker/second/target/release/second-opinion $(CAMPUS)
	walker/second/target/release/second-opinion $(CAMPUS) --tour

campus:
	$(MAKE) -j3 campus-part-main campus-part-14 campus-part-11
	$(PY) scripts/campus/grounds.py $(CAMPUS) "$(PGMAPS)" $(KEEP)
	$(PY) scripts/campus/finish.py $(CAMPUS)
	$(PY) scripts/campus/under.py $(CAMPUS)
	$(PY) scripts/campus/edits.py apply $(CAMPUS) $(KEEP)
	$(PY) scripts/campus/picture.py $(CAMPUS)
	$(MAKE) campus-check CAMPUS=$(CAMPUS)
	$(PY) scripts/campus/pieces.py split $(CAMPUS) $(KEEP)

# After a change of campus/materials.json: the rooms in their new materials, nothing built again.
campus-materials:
	$(PY) scripts/campus/finish.py $(CAMPUS)
	$(PY) scripts/campus/under.py $(CAMPUS)
	$(PY) scripts/campus/edits.py apply $(CAMPUS) $(KEEP)
	$(MAKE) campus-check CAMPUS=$(CAMPUS)
	$(PY) scripts/campus/pieces.py split $(CAMPUS) $(KEEP)

# Each starts from where its walls were last time.
campus-part-main:
	$(PY) scripts/campus/source.py "$(PGMAPS)" $(CAMPUS)/parts/main/plan.pkl
	$(PY) scripts/campus/build.py $(CAMPUS)/parts/main/plan.pkl $(CAMPUS)/parts/main --scale $(SCALE) \
	  --layout $(KEEP)/layout > $(CAMPUS)/parts/main/log.txt || { cat $(CAMPUS)/parts/main/log.txt; exit 1; }

campus-part-14 campus-part-11: campus-part-%:
	$(PY) scripts/campus/facility.py "$(PGMAPS)" $* $(CAMPUS)/parts/$*/plan.pkl > /dev/null
	$(PY) scripts/campus/build.py $(CAMPUS)/parts/$*/plan.pkl $(CAMPUS)/parts/$* --scale $(SCALE) \
	  --layout $(KEEP)/layout/$* > $(CAMPUS)/parts/$*/log.txt || { cat $(CAMPUS)/parts/$*/log.txt; exit 1; }

# Newest PGMaps -> campus/source, then everything again on top of it.
campus-update:
	$(PY) scripts/campus/fetch.py $(FROM) $(if $(REF),--ref $(REF))
	$(MAKE) campus PGMAPS=campus/source

# Only if the survey itself changes: what it gives is kept in campus/source/lidar.npz.
campus-lidar:
	$(PY) scripts/campus/lidar.py $(FROM)

# Keep what was built in the game: make campus-keep SAVE=my_world.zip
campus-keep:
	@test -n "$(SAVE)" || { echo "usage: make campus-keep SAVE=world.zip (or a world folder, .schem, .litematic)"; exit 2; }
	$(PY) scripts/campus/edits.py capture $(CAMPUS) $(KEEP) "$(SAVE)"
	$(MAKE) campus-check CAMPUS=$(CAMPUS)
	$(PY) scripts/campus/pieces.py split $(CAMPUS) $(KEEP)

# Straight from the pieces in the repository, nothing built. All, or PIECES="07 04/2".
campus-load:
	$(PY) scripts/campus/pieces.py join $(KEEP) out/campus-load/blocks.csv $(PIECES)
	$(PY) scripts/blocks_to_minecraft.py out/campus-load/blocks.csv out/campus-load/campus.schem --format schem > /dev/null
	$(PY) scripts/blocks_to_minecraft.py out/campus-load/blocks.csv out/campus-load/campus.litematic --format litematic > /dev/null
	@ls out/campus-load/campus.schem out/campus-load/campus.litematic

campus-check:
	[ -d walker/node_modules ] || npm ci --prefix walker
	node walker/walk_stairs.mjs $(CAMPUS) > $(CAMPUS)/walk.txt & walk=$$!; \
	$(PY) scripts/campus/audit.py $(CAMPUS); audit=$$?; \
	wait $$walk || { cat $(CAMPUS)/walk.txt; exit 1; }; tail -1 $(CAMPUS)/walk.txt; exit $$audit
	node walker/walk_stairs.mjs $(CAMPUS) --tour $(CAMPUS)/tours.json > $(CAMPUS)/tours.txt || { cat $(CAMPUS)/tours.txt; exit 1; }
	@tail -1 $(CAMPUS)/tours.txt

# The world's name says which build it is, so campus-keep can tell.
campus-world:
	rm -rf $(CAMPUS)/world $(CAMPUS)/world.zip        # the exporter adds to what is there
	WORLD_NAME="UNBC campus build $$($(PY) scripts/campus/edits.py stamp $(CAMPUS))" \
	EXPORT_FLAGS="$$($(PY) scripts/campus/grounds.py spawn $(CAMPUS))" \
	  renderers/mcweb/run.sh all $(CAMPUS)/blocks.csv $(CAMPUS)/world

# The same campus as a world of Rustcraft, another game (github.com/rustcraft-dev/rustcraft).
campus-rustcraft:
	$(PY) scripts/campus/rustcraft.py $(CAMPUS) $(CAMPUS)/rustcraft/unbc-campus

# The same campus in either game; play.py says what each of them does.
play-minecraft:
	$(PY) play.py minecraft --build $(CAMPUS)
play-rustcraft:
	$(PY) play.py rustcraft --build $(CAMPUS)

# The web page of .github/workflows/pages.yml: PAGE=folder, and the browser client
# in it if CLIENT= names an unpacked minecraft-web-client.
PAGE ?= out/page
campus-page:
	mkdir -p $(PAGE)
	$(PY) scripts/campus/pieces.py split $(CAMPUS) $(CAMPUS)/pieces > /dev/null
	$(PY) scripts/campus/webpage.py $(CAMPUS) $(PAGE)
	[ -z "$(CLIENT)" ] || CLIENT="$(CLIENT)" sh campus/page/client.sh $(CAMPUS)/world.zip $(PAGE)

# The same wing transforms, drawn by the PARSER's floor viewer instead of by
# the stick diagram here: real wall poche, door swings, stair arrows. Reads the
# RVT directly, so it needs the submodule and its deps (make parser-setup).
RECTIFY_PLAN_OUT ?= out/rectify-plan
rectify-plan:
	$(PY) scripts/preview_rectify.py "$(IFC)" --json $(RECTIFY_PLAN_OUT)/wings.json --no-svg
	cd parsers/reviter && node --experimental-strip-types --max-old-space-size=6000 \
	  scripts/rectify-plan.ts "$(CURDIR)/$(RVT)" \
	  --wings "$(CURDIR)/$(RECTIFY_PLAN_OUT)/wings.json" \
	  --out-dir "$(CURDIR)/$(RECTIFY_PLAN_OUT)"
	@echo "SVGs in $(RECTIFY_PLAN_OUT); rasterise with parsers/reviter/scripts/render-svg.ts"
	@echo "Add --no-contact to the node line for the hull-only ablation (RECTIFY.md)."

# Stage 0 + the whole pipeline, from the proprietary format.
rvt:
	$(PY) scripts/pipeline.py "$(RVT)" --pitch $(PITCH) --name $(NAME)

p1:
	$(PY) scripts/pipeline.py "$(IFC)" --pitch 1.0 --name unbc_1m

p05:
	$(PY) scripts/pipeline.py "$(IFC)" --pitch 0.5 --name unbc_0p5m

all: p1 p05

voxels:
	$(PY) scripts/pipeline.py "$(IFC)" --pitch $(PITCH) --name $(NAME)

viewer:
	scripts/serve_viewer.sh

# Export MCWEB_WORLD's blocks.csv to an Anvil save and launch the local
# minecraft-web-client (real vanilla block models: doors/stairs/slabs/fences).
# serve_client.sh clones + wires up the client and auto-loads the world.
mcweb:
	renderers/mcweb/run.sh export "$(MCWEB_WORLD)/blocks.csv" "$(MCWEB_WORLD)/world"
	renderers/mcweb/run.sh pack "$(MCWEB_WORLD)/world"
	renderers/mcweb/serve_client.sh "$(MCWEB_WORLD)/world.zip"

# BlockCraft (cube-engine fallback renderer). Both targets regenerate the
# building data from WORLD's blocks.csv first (idempotent, ~seconds).
blockcraft:
	$(PY) scripts/setup_blockcraft.py "$(WORLD)/blocks.csv"
	scripts/run_blockcraft.sh

blockcraft-static:
	$(PY) scripts/setup_blockcraft.py "$(WORLD)/blocks.csv"
	scripts/build_blockcraft_static.sh serve

blockcraft-stop:
	scripts/run_blockcraft.sh stop

clean:
	rm -rf out/unbc_* web/data/unbc_* web/data/datasets.json

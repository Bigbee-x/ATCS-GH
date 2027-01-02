# Roadside sign artwork

`valiborn.svg`, `akwaaba.svg` and `connect.svg` are the earlier project-authored
billboard designs. They are no longer loaded: `BillboardBuilder.gd` now paints
each advert's artwork procedurally at start-up and fits the lettering in Godot.
The brands are the project's own or invented for the simulation; the copy is
illustrative, not an actual advertiser placement or endorsement.

Edit `StreetSignLayout.gd` to move or add billboards. The same site list
reserves the ground in `EnvironmentBuilder.gd`, so buildings and trees keep
off it, and `blocks_view()` keeps street trees out of each face's sightline.

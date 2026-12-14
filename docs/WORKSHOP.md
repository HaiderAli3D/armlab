# Running a workshop with ArmLab

For the person in charge of the room. How each screen works is in the [guide](GUIDE.md).

## Before the day

1. **Ask people to install ArmLab at home.** Send them the [install steps](../README.md#install). Every laptop
   shows one security warning, and the steps cover it.
2. **Put the files on a USB stick,** in case the wifi is bad. They are on the
   [Releases page](https://github.com/HaiderAli3D/armlab/releases/latest):
   - `ArmLab-Setup.exe` (Windows)
   - `ArmLab-Setup-Offline.exe` (Windows laptops without WebView2 and without internet, 317 MB)
   - `ArmLab-Mac-arm64.dmg` (Mac with an Apple chip)
   - Intel Macs are no longer supported (the last Intel version, `ArmLab-Mac-x86_64.dmg`, gets no updates)
3. **Plan for blocked laptops.** Some school and work laptops refuse the app. Use the
   [old web version](OLD-WEB-VERSION.md) there. It needs wifi to install.
4. **Update your own laptop** before the workshop, not during it.
5. **Rehearse** with [virtual arms](GUIDE.md#try-it-without-an-arm). You can also
   [rehearse numbering new motors](GUIDE.md#simulator).

## Start of the day: check each arm

1. Plug in the power, then USB, and open ArmLab. Check that **Follower** is not grey and does not say
   "(virtual)", "(v)" or "(sim)". Click it: the board should be listed as Follower with about 12 V. All six joint cards should show
   values.
2. **Motors off:** move each joint by hand. The 3D arm must turn the same way. The gripper should read about 0 %
   closed and 100 % open. If not, [calibrate](GUIDE.md#calibrate). If a joint is mirrored in the 3D view, see
   [settings](DEVELOPING.md#settings-in-configjson).
3. Press **RELAX**. The joints should feel stiff and sink slowly.
4. Press **ARM**. The shoulder and elbow usually rest just past their range, so expect them to move back in.
5. Set **Speed** to 20 % and move each joint a little both ways.
6. Play the tricks you plan to use. Check that **Ready** and **Rest** clear the table.
7. Press **Space** during a trick: the arm must stop. Hold a movement key and switch to another window: the arm
   must stop.

## With the group

- Read the [safety rules](GUIDE.md#safety-rules) out loud. Show everyone the 12 V plug.
- On a projector, use full screen (**F11**, Mac: the green button) and the show layout (**`**).
- Start at a low speed. ArmLab starts at 100 %.
- During breaks, support the arms and press **RELAX**, so the motors can cool.

## End of the day

1. Click **Rest** and wait until the arm stops. With two followers, do this for **ARM A** and **ARM B**.
2. Support **every** arm and close ArmLab. If it asks, choose **Relax and quit**: all arms go limp.
3. Unplug the power.
4. To remove tricks people made, click the bin on each tile in **Teach** under **Your movements**. To keep one, use
   **File > Export trick** first.

With the old web version, press **RELAX** while you support the arm, *then* close its black window. It does not
ask.

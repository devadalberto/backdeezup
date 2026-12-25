# Clean Up Google Photos

How to delete photos from Google Photos and free the storage they use, without losing any of them.

You do this by hand in the browser. Google doesn't let an app such as backdeezup delete photos that are already in
your library.

The pictures on this page are drawings with invented photos and numbers, not screenshots. Google changes its pages now
and then, so a button may look different or sit somewhere else. The steps were checked against Google's help pages in
December 2026.

## Read this first

- **Deleting is not only online.** A photo you delete in Google Photos is also deleted from every phone and tablet that
  has backup turned on. [Step 5](#5-turn-off-backup-on-your-phones) prevents that.
- **It also leaves shared albums.** Other people lose a photo you delete, unless they saved their own copy.
- **The trash is the only undo.** Deleted photos stay there for 30 days. After that, or once you empty the trash,
  nobody can bring them back.
- **The storage comes back only when the trash is emptied**, by you or after the 30 days.

## 1. Check that deleting frees storage

Some photos use no storage, so deleting them frees nothing. That is the case for photos backed up before June 1, 2021
in "High quality" (now "Storage saver") or "Express" quality. Photos in "Original quality" count, whatever their age.

1. Open [photos.google.com/quotamanagement](https://photos.google.com/quotamanagement) and see how much Photos uses.
2. Look at the groups under it, such as large photos and videos. If a few videos take most of the space, deleting only
   those may be enough.

![Drawing of the Storage page: 1, the storage used by Photos, Gmail and Drive. 2, groups to review, such as large photos and videos](images/google-photos-cleanup/1-storage.png)

If Photos uses close to nothing, you can stop here.

## 2. Download a full copy

`make photos-run` is not enough for this. It saves pictures and videos that are in Google **Drive**, and can't see
photos that are only in Google Photos. Use Google Takeout:

1. Open [takeout.google.com](https://takeout.google.com) and click **Deselect all**.
2. Select **Google Photos** only.
3. Click **Next step**. Choose the download link by email, `.zip`, and the largest size, 50 GB, so there are fewer files.
4. Click **Create export** and wait for the email. A large library can take hours or days.

![Drawing of Google Takeout: 1, Deselect all. 2, Google Photos selected. 3, file size 50 GB. 4, Create export](images/google-photos-cleanup/2-takeout.png)

Download every part. The links work for about 7 days, and each part can be downloaded 5 times.

If you already have an export, compare its newest photo with the newest one in Google Photos. Sort by date added too,
because an old photo may have been added later. If anything is newer than the export, make a new one.

## 3. Check the copy

Don't delete anything before all of this is true:

- [ ] Every part is there and opens. This command prints `OK` or `DAMAGED` for each one:

    ```bash
    for f in takeout-*.zip; do
      unzip -tq "$f" >/dev/null && echo "OK       $f" || echo "DAMAGED  $f"
    done
    ```

- [ ] After unpacking, the number of photos and videos looks right:

    ```bash
    find Takeout -type f ! -name '*.json' ! -name '*.html' | wc -l
    ```

- [ ] You opened a few photos **and** a few videos from the oldest year, the newest year and some in between.
- [ ] There are two copies on two different disks. Once Google's copy is gone, a single disk is all you have.

Keep the `.json` files. They hold details such as comments that aren't in the photos themselves.

backdeezup has no command yet that imports a Takeout export. If yours is already in backdeezup, also check a few of its
photos at `/photos/`, and keep the export.

## 4. Look in the places an export can miss

| Place | What to do |
|---|---|
| **Locked Folder** | Google doesn't say whether Takeout includes it. Open it and see what is there. Move out what you want exported, or save it another way. Photos deleted from this folder skip the trash and are gone at once. |
| **Shared albums** | An export can leave out photos that other people added. Save the ones you want to your own library before you export. |
| **Trash** | Open it and restore anything you want to keep, before it runs out of days. |

If you moved or saved anything here, make a new export and check it again.

## 5. Turn off backup on your phones

Do this on **every** phone and tablet that uses this Google account.

1. In the Google Photos app, tap your profile picture, then **Google Photos settings** > **Backup**.
2. Turn **Backup** off.

![Drawing of the Backup page on a phone: 1, the Backup switch, turned off](images/google-photos-cleanup/3-phone-backup.png)

Leave it off. If you turn it on again later, the phone may upload the same photos again, or delete its own copy of the
ones you deleted.

**Undo backup** on the same page is a shortcut when you only want to remove what that one phone uploaded. It deletes
those photos from Google Photos, also from albums, shared albums and the Locked Folder, and keeps them on the phone.

## 6. Test with a few photos

Use a computer for this, not the phone app. Deleting in the app also deletes the photo from that phone.

1. Pick three photos you don't mind losing. At least one should also be on your phone.
2. Delete them as in step 7.
3. Look at the phone after a few minutes. The photo should still be in the phone's own gallery.

If it disappeared, restore it from the trash and go back to step 5: a device still has backup on.

## 7. Delete the rest

Work in parts, such as one year at a time. Very large selections make the browser slow, and may miss photos that haven't
loaded.

1. Open [photos.google.com](https://photos.google.com) on a computer. Point at the first photo and click its round
   check mark.
2. Scroll slowly to the last one, so everything in between loads. Hold **Shift** and click it.
3. Check the number at the top, then click the trash icon.

![Drawing of the photo library: 1, click the first photo. 2, hold Shift and click the last photo. 3, the trash icon at the top right](images/google-photos-cleanup/4-select.png)

Read the question, then click **Move to trash**.

![Drawing of the question "Move to trash?": 1, the Move to trash button](images/google-photos-cleanup/5-move-to-trash.png)

If Google says **Delete permanently** instead, click Cancel. It means the trash is full, so there would be no undo. Check
and empty the trash first (step 8), then go on.

Repeat until everything you want gone is in the trash.

## 8. Check the trash, then empty it

Waiting a few days here costs nothing but the storage. It is the last point where you can change your mind.

1. Click **Trash** and look through it.
2. To keep something, select it and click **Restore**. It goes back to your library and its albums.
3. When you are sure, click **Empty trash** and confirm. **This can't be undone.**

![Drawing of the trash: 1, the deleted photos with the days left. 2, Restore. 3, Empty trash](images/google-photos-cleanup/6-trash.png)

## 9. Check the result

- [ ] [one.google.com/storage](https://one.google.com/storage) shows less used by Photos. Google says this can take
  48 to 72 hours after a large deletion.
- [ ] Your photos still open from your own copy, on both disks.

backdeezup doesn't delete its saved photos when you delete them from Google Photos.

## If something goes wrong

| What you see | What to do |
|---|---|
| Photos disappeared from a phone | Restore them from the trash in Google Photos, then turn off backup on that phone. |
| Deleted photos came back | A device with backup on uploaded them again. Turn off backup there and delete them again. |
| Storage didn't go down after 72 hours | Check that the trash is empty. If it is, the photos may not have counted ([step 1](#1-check-that-deleting-frees-storage)), or Gmail and Drive use the space. |
| Someone lost a photo in a shared album | Restore it from the trash, or send it from your copy. |

## Google's help pages

- [Delete photos and videos](https://support.google.com/photos/answer/6128858)
- [Restore deleted photos and videos](https://support.google.com/photos/answer/9343482)
- [Manage your storage in Google Photos](https://support.google.com/photos/answer/9284827)
- [What counts toward storage](https://support.google.com/photos/answer/10100180)
- [Clear space in Drive, Gmail and Photos](https://support.google.com/drive/answer/6374270)
- [Locked Folder](https://support.google.com/photos/answer/10694388)
- [Download your Google data](https://support.google.com/accounts/answer/3024190)

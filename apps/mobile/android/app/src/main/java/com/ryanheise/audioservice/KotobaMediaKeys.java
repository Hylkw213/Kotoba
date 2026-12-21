package com.ryanheise.audioservice;

import android.content.Intent;
import android.support.v4.media.session.MediaSessionCompat;
import android.view.KeyEvent;

import java.lang.reflect.Field;

/**
 * Keeps the media keys PLAY and PAUSE apart (#192). audio_service turns
 * them, like PLAY_PAUSE and the headset button, into one "click" that
 * toggles, so a car or headset that sends PAUSE as it disconnects started
 * the book. Its own buttons (notification, lock screen) use other key codes
 * and are left alone, and so is everything else the session gets.
 *
 * In audio_service's package to reach the running service; the session is
 * found by its type, as release builds rename private fields.
 */
public final class KotobaMediaKeys {
    private KotobaMediaKeys() {}

    /** Puts the callback in place; false when the service isn't running. */
    public static boolean install() {
        final AudioService service = AudioService.instance;
        if (service == null) return false;
        try {
            for (Field f : AudioService.class.getDeclaredFields()) {
                if (f.getType() != MediaSessionCompat.class) continue;
                f.setAccessible(true);
                final MediaSessionCompat session = (MediaSessionCompat) f.get(service);
                if (session == null) return false;
                session.setCallback(service.new MediaSessionCallback() {
                    @Override
                    public boolean onMediaButtonEvent(Intent intent) {
                        @SuppressWarnings("deprecation")
                        final KeyEvent event = intent == null || intent.getExtras() == null
                                ? null
                                : (KeyEvent) intent.getExtras().getParcelable(Intent.EXTRA_KEY_EVENT);
                        if (event != null) {
                            final int code = event.getKeyCode();
                            if (code == KeyEvent.KEYCODE_MEDIA_PLAY || code == KeyEvent.KEYCODE_MEDIA_PAUSE) {
                                if (event.getAction() == KeyEvent.ACTION_DOWN && event.getRepeatCount() == 0) {
                                    if (code == KeyEvent.KEYCODE_MEDIA_PLAY) onPlay();
                                    else onPause();
                                }
                                return true;
                            }
                        }
                        return super.onMediaButtonEvent(intent);
                    }
                });
                return true;
            }
        } catch (Exception e) {
            // A version of audio_service that looks different: keys toggle as before.
        }
        return false;
    }
}

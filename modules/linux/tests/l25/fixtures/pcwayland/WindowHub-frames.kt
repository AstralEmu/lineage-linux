// A launch from a display wins for a window of its own; a dialog stays with its parent.
        val launchDisplay = if (parent == null) takeLaunchDisplay(record) else null
        val shown = launchDisplay?.let(::contextOn) ?: context
        val density = shown.resources.displayMetrics.density.toDouble()
        val frame = FRAMES.getValue(record.isSelfDecorated)
        val caption = (frame.captionDp * density).toInt()
        val intent = Intent(context, frame.activity)
            .putExtra(WindowActivity.EXTRA_WINDOW, window)
            .setIdentifier(taskIdentifierOf(record))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_MULTIPLE_TASK or Intent.FLAG_ACTIVITY_NEW_DOCUMENT)
        parent?.let { return openOver(it, intent, record, density, caption) }
        val metrics = shown.getSystemService(WindowManager::class.java).maximumWindowMetrics.bounds
        val b = WindowPlacement.launchBounds(record.width, record.height, density, metrics.width(), metrics.height(), caption)
        val options = ActivityOptions.makeBasic().setLaunchBounds(rectOf(b))
        launchDisplay?.let(options::setLaunchDisplayId)
        context.startActivity(intent, options.toBundle())
    }
--FRAMES--
        private val FULLSCREEN_REQUESTS = setOf(WindowRequest.FULLSCREEN, WindowRequest.EXIT_FULLSCREEN)

        /** Launcher3 reads it (LinuxApps.TASK_PREFIX): change both together. */
        private const val TASK_APP_PREFIX = "org.lineageos.pcwayland.app:"
        private val FRAMES = mapOf(
            false to Frame(WindowActivity::class.java, captionDp = 40),
            // The client's own title bar is part of its pixels: the content starts at the task's top.
            true to Frame(SelfDecoratedWindowActivity::class.java, captionDp = 0),
        )
    }
